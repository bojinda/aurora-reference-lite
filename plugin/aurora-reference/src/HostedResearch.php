<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** Manages a single private operation across authenticated WordPress requests. */
final class HostedResearch {
    private const STATE_LIMIT=3_500_000;

    public static function enabled(): bool {
        return BackendSetup::site();
    }

    private static function check(bool $ok): void {
        if (!$ok) throw new \RuntimeException('Hosted research unavailable.');
    }

    private static function socket_paths(string $temp, string $operation): array {
        self::check(preg_match('/\A[a-f0-9]{32}\z/D',$operation)===1);
        $encoded=rtrim(strtr(base64_encode(hex2bin($operation)),'+/','-_'),'=');
        $slot=$temp.'/ask-'.$encoded;
        $socket=$slot.'/s';
        self::check(strlen($socket)<=ProfileResearchChannel::UNIX_SOCKET_PATH_LIMIT &&
            preg_match('~\A/[a-zA-Z0-9_./-]+\z~D',$socket)===1);
        return [$slot,$socket];
    }

    private static function proof(string $identity): string {
        return hash_hmac('sha256',wp_json_encode([
            'tcrc-hosted-research-v1',get_current_blog_id(),site_url(),TCRC_CA_BACKEND_RELEASE,
            research_account(),research_session(),$identity,
        ]),wp_salt('auth'));
    }

    private static function pending(string $handle): array {
        return ['status'=>'pending','poll_handle'=>$handle];
    }

    private static function unknown(): \WP_Error {
        return new \WP_Error('tcrc_ca_outcome_unconfirmed',
            'The request outcome could not be confirmed. Check recorded usage before asking again.',['status'=>502]);
    }

    private static function activation(array $initial,string $project): array {
        return BackendSetup::provider_control([
            'action'=>'research-status','actor'=>research_account(),'subject'=>$initial['subject'],
            'policy'=>$initial['policy'],'indexed'=>$initial['hybrid'],'collections'=>$initial['work']['collections'],
            'project'=>$project,
        ]);
    }

    public static function limit_scope(?string $reason): ?string {
        return match($reason) {
            'site_daily_limit' => 'organization',
            'spending_limit', 'global_limit', 'dollar_limit', 'token_limit', 'advanced_reserve',
            'migration_allocation_exceeded','provider_dollar_limit_openai-default' => 'organization',
            default => null,
        };
    }

    public static function availability(array $collections, string $mode, ?string &$issue = null): string {
        $issue='Research needs a configured workspace, published documents and a current index.';
        if (!self::enabled() || !$collections) return 'unavailable';
        try {
            // Match the ordered subject used for Ask, regardless of WordPress role assignment order.
            $issue='Save the research instructions in setup or Settings before enabling Research.';
            $policy=profile_policy_snapshot();
            $roles = ProfileResearchAuthority::research_roles(facts());
            $status=self::activation([
                'subject'=>['account'=>research_account(),'roles'=>$roles,'modes'=>['standard']],
                'policy'=>$policy,'hybrid'=>PublishedResearch::indexed_settings($mode),
                'work'=>['collections'=>array_column($collections,'id')],
            ],ManagedProviderAdmin::project());
        } catch (\Throwable $error) {
            return 'unavailable';
        }
        $problem=$status['funding_problem']??$status['configuration_problem']??$status['problem']??null;
        $issue=match(true) {
            !empty($status['fault'])=>'Recorded usage needs review. Check Settings before enabling Research.',
            is_string($problem)=>ManagedProviderAdmin::message($problem),
            !empty($status['paused'])=>'Research is paused. Review Provider connections when you are ready to enable it.',
            empty($status['enabled'])=>'Enable the approved research modes in Provider connections.',
            default=>null,
        };
        if (($status['paused']??false) || ($status['fault']??false)) return 'unavailable';
        return self::limit_scope($status['problem']??null) ??
            (($status['enabled']??false)===true ? 'available' : 'unavailable');
    }

    private static function same_release(array $config,array $state): bool {
        return self::enabled() && BackendSetup::research_config()===$config &&
            ManagedProviderAdmin::project()===$state['project'];
    }

    // Each PHP request takes the same lock. A replacement file keeps the
    // accepted checkpoint intact if PHP stops while writing the next one.
    private static function save(string $slot,array $state): void {
        $raw=wp_json_encode($state,JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
        self::check(is_string($raw)&&strlen($raw)<=self::STATE_LIMIT);
        $mask=umask(0077);
        try {
            self::check(file_put_contents($slot.'/next',$raw)===strlen($raw));
            self::check(rename($slot.'/next',$slot.'/state'));
        } finally {
            umask($mask);
        }
    }

    public static function start(\WP_REST_Request $request,ProfileResearchAuthority $authority,array $p,
                                 string $client,float $started) {
        $config=BackendSetup::research_config();
        $initial=$authority->initial();
        self::check(self::enabled() && $config!==null && $initial['schema']===2);
        $operation=$initial['request_id'];
        $deadline=$started+ProfileResearchChannel::session_seconds($initial['hybrid']['configuration']);
        $authority->bound_until($deadline);
        $continuation=$authority->continuation();
        $deadline=$continuation['deadline'];
        $identity=$operation.'.'.(string)(int)($deadline*1e6);
        $handle=$identity.'.'.self::proof($identity);
        try {
            [$slot]=self::socket_paths($config['temp'],$operation);
        } catch (\RuntimeException $error) {
            return self::unknown();
        }
        if (is_dir($slot)) return self::unknown();

        $project=ManagedProviderAdmin::project();
        $status=self::activation($initial,$project);
        if (($status['enabled']??false)!==true) {
            $problem=$status['problem']??null;
            $reason=$status['funding_problem']??match (true) {
                !empty($status['paused']) => 'paused',
                in_array($problem,['openai_answer_model_unavailable','openai_evidence_model_unavailable'],true),
                self::limit_scope($problem)==='organization' => $problem,
                default => 'profile_changed',
            };
            return ProfileResearch::complete(['status'=>'refused','reason'=>$reason],$p,$client,$initial,$authority);
        }
        $state=['handle'=>$handle,'started'=>$started,'project'=>$project,'activation'=>$status['matched_identity'],
            'key'=>bin2hex(random_bytes(32)),'current'=>$continuation,'transition'=>null,
            'payload'=>$p,'client'=>$client];
        $authority->refresh();
        self::check(self::same_release($config,$state));
        $initial['work']['dimensions']=(object)$initial['work']['dimensions'];
        $guest = $initial['subject']['roles'] === ['guest'];
        $network = $guest ? GuestResearch::network_key() : null;
        if ($guest && $network === null)
            return ProfileResearch::complete(['status'=>'refused','reason'=>'guest_busy'],$p,$client,$initial,$authority);
        $result=BackendSetup::launch_research($config,$operation,$deadline,[
            'state'=>$state,
            'worker'=>['key'=>$state['key'],'project'=>$project,'activation'=>$state['activation'],'initial'=>$initial],
        ], $network);
        if ($guest) GuestResearch::schedule_cleanup();
        if ($guest && in_array($result['error'] ?? '', ['guest_throttled','guest_busy','accounting_busy'], true))
            return ProfileResearch::complete(['status'=>'refused',
                'reason'=>($result['error'] === 'accounting_busy' ? 'guest_busy' : $result['error'])],
                $p,$client,$initial,$authority);
        if (($result['started']??false)!==true) return self::unknown();
        return self::pending($handle);
    }

    public static function poll(\WP_REST_Request $request) {
        $nonce=research_nonce($request);
        try {
            self::check(self::enabled()&&$request->is_json_content_type()&&strlen($request->get_body())<=256);
            $input=$request->get_json_params();
            $handle=$input['poll_handle']??null;
            self::check(is_array($input)&&count($input)===1&&is_string($handle)&&
                preg_match('/\A([a-f0-9]{32})\.([0-9]{1,16})\.([a-f0-9]{64})\z/D',$handle,$parts)===1);
            ProfileResearchAuthority::fresh_session(research_account(),research_session(),$nonce);
            self::check(hash_equals(self::proof($parts[1].'.'.$parts[2]),$parts[3]));
        } catch (\Throwable $error) {
            return new \WP_Error('tcrc_ca_poll_forbidden','This research request is unavailable in the current session.',['status'=>403]);
        }
        if (hrtime(true)/1000 >= (int)$parts[2]) return self::unknown();
        $config=BackendSetup::research_config();
        if ($config===null) return self::unknown();
        try {
            [$slot,$socket]=self::socket_paths($config['temp'],$parts[1]);
        } catch (\RuntimeException $error) {
            return self::unknown();
        }
        $lock=@fopen($slot.'/poll.lock','rb');
        if (!is_resource($lock)) return self::unknown();
        try {
            if (!flock($lock,LOCK_EX|LOCK_NB)) return self::pending($handle);
            $raw=@file_get_contents($slot.'/state',false,null,0,self::STATE_LIMIT+1);
            self::check(is_string($raw)&&strlen($raw)<=self::STATE_LIMIT);
            $state=json_decode($raw,true,64,JSON_THROW_ON_ERROR);
            self::check(hash_equals($state['handle'],$handle));
            $key=hex2bin($state['key']);
            clearstatcache(true,$socket);
            if (!file_exists($socket) && hrtime(true)/1e9 < $state['started']+8)
                return self::pending($handle);
            [$kind,$value]=ProfileResearchChannel::poll($socket,$key,'I',['frame'=>0]);
            if ($kind==='C') {
                // An interrupted PHP request may have saved its checkpoint
                // before the worker consumed the reply. Recheck the original
                // phase if that exact challenge is still pending.
                $digest=ProfileResearchAuthority::digest($value);
                $current=($state['transition']['digest']??null)===$digest
                    ? $state['transition']['prior'] : $state['current'];
                $authority=ProfileResearchAuthority::resume($current,$nonce);
                try {
                    self::check(self::same_release($config,$state));
                    $reply=($value['schema']??null)===2 ? $authority->respond_indexed($value) : $authority->respond($value);
                    self::check(self::same_release($config,$state));
                    $state['current']=$authority->continuation();
                } catch (\Throwable $error) {
                    $reply=($value['schema']??null)===2 ? ['schema'=>2,'denied'=>true]
                        : ['schema'=>1,'challenge'=>$value,'denied'=>true];
                    $state['current']=$current;
                }
                $state['transition']=['digest'=>$digest,'prior'=>$current];
                self::save($slot,$state);
                // If this connection is lost, the next browser poll observes
                // current worker state before a further authority reply.
                try { ProfileResearchChannel::poll($socket,$key,'R',['challenge_sha256'=>$digest,'reply'=>$reply]); }
                catch (\Throwable $error) { /* The worker owns the outcome. */ }
                return self::pending($handle);
            }
            self::check($kind==='F');
            if (($value['state']??null)==='running') return self::pending($handle);
            $authority=ProfileResearchAuthority::resume($state['current'],$nonce);
            $initial=$state['current']['initial'];
            $result=ProfileResearchChannel::polled_result($value,$initial,$authority);
            if ($result['status']==='settled') {
                try {
                    self::check(self::same_release($config,$state));
                    $active=self::activation($initial,$state['project']);
                    self::check(($active['matched_identity']??null)===$state['activation']);
                    $authority->confirm_disclosure($result['binding']);
                    self::check(self::same_release($config,$state));
                } catch (\Throwable $error) {
                    $result=['status'=>'settled_withheld'];
                }
            }
            $payload=$state['payload'];
            if ($result['status']!=='settled' && authorize('standard')!==true)
                unset($payload['terminology']);
            return ProfileResearch::complete($result,$payload,$state['client'],$initial,$authority);
        } catch (\Throwable $error) {
            return self::unknown();
        } finally {
            fclose($lock);
        }
    }
}
