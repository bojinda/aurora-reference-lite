<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;
require_once __DIR__.'/ProfilePolicySnapshot.php';
require_once __DIR__.'/ProfileResearchChannel.php';

/** Internal, request-local WordPress authority. Not a REST route or a grant to spend.
 * Keep this object in the original authenticated PHP request for all phases.
 * No browser cookies, session tokens, or nonces are returned to the provider.
 */
final class ProfileResearchAuthority {
    private const PHASES=['before_reserve','before_count','before_claim','before_disclosure'];
    private const INDEXED_PHASES=['before_query_reserve','before_embedding_claim','before_indexed_count',
        'before_answer_claim','before_disclosure'];
    private const HISTORICAL='ad08a20ba26f4f81acc87ad68ea5c087';
    private int $phase=0;
    private bool $closed=false;
    private array $initial;
    private ?array $binding=null;
    private ?string $semantic_target=null;
    private ?array $indexed_evidence=null;
    private bool $indexed_disclosure=false;
    private array $nonces=[];
    private string $body;
    private string $nonce;
    private string $session;
    private int $account;
    private string $request_id;
    private float $deadline;
    private string $research_mode;
    private bool $indexed_stream=false;

    private static function check(bool $ok):void {
        if(!$ok)throw new \RuntimeException('Research authority unavailable.');
    }
    private static function hex($v,int $n=64):bool {
        return is_string($v)&&strlen($v)===$n&&preg_match('/\A[a-f0-9]+\z/D',$v)===1;
    }
    private static function keys($v,array $keys):bool {
        return is_array($v)&&count($v)===count($keys)&&!array_diff(array_keys($v),$keys);
    }
    private static function canonical($v):string {
        $sort=static function($item)use(&$sort){
            if(!is_array($item))return $item;
            if(!array_is_list($item))ksort($item,SORT_STRING);
            foreach($item as &$child)$child=$sort($child);
            unset($child);return $item;
        };
        return json_encode($sort($v),JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_LINE_TERMINATORS);
    }
    public static function digest($v):string {return hash('sha256',self::canonical($v));}
    private static function now():float {return hrtime(true)/1e9;}

    private function __construct(?\WP_REST_Request $request,string $request_id,string $mode, ?array $saved=null, string $rest_nonce=''){
        self::check(ResearchModes::valid($mode));
        $this->research_mode=$mode;
        if ($saved!==null) {
            $this->account=research_account();
            $this->session=research_session();
            $this->nonce=$rest_nonce;
            $this->request_id=$request_id;
            foreach (['body','deadline','initial','phase','binding','semantic_target',
                      'indexed_evidence','indexed_disclosure','indexed_stream','nonces'] as $field) {
                $this->$field=$saved[$field];
            }
            return;
        }
        self::check($request->get_method()==='POST'&&$request->is_json_content_type()&&self::hex($request_id,32)&&$request_id!==self::HISTORICAL);
        $this->request_id=$request_id;
        $this->body=$request->get_body();
        $this->nonce=research_nonce($request);
        $this->account=research_account();
        $this->session=research_session();
        self::check($this->account!==0&&$this->session!==''&&$this->nonce!==''&&strlen($this->body)<=16384);
        $started=self::now();
        $this->deadline=$started+ProfileResearchChannel::EXTENDED_SECONDS;
        $this->initial=$this->read();
        $this->deadline=$started+ProfileResearchChannel::session_seconds($this->initial['hybrid']['configuration']??[]);
    }
    public static function open(\WP_REST_Request $request,string $request_id,string $mode):self {
        try{return new self($request,$request_id,$mode);}
        catch(\Throwable $e){throw new \RuntimeException('Research authority unavailable.');}
    }
    // Only the hosted controller reads/writes this state in its locked
    // private operation directory. Login tokens and REST nonces stay request-local.
    public function continuation(): array {
        return ['body'=>$this->body,'request_id'=>$this->request_id,'deadline'=>$this->deadline,
            'initial'=>$this->initial,'phase'=>$this->phase,
            'binding'=>$this->binding,'semantic_target'=>$this->semantic_target,
            'indexed_evidence'=>$this->indexed_evidence,'indexed_disclosure'=>$this->indexed_disclosure,
            'indexed_stream'=>$this->indexed_stream,'nonces'=>$this->nonces,'research_mode'=>$this->research_mode];
    }

    public function refresh(): void {
        self::check($this->read()===$this->initial);
    }

    public function bound_until(float $deadline): void {
        $this->deadline=min($this->deadline,$deadline);
    }

    public static function resume(array $state, string $nonce): self {
        // Construct a request-local object from server-owned values. In
        // particular never call open() to replace the original snapshot.
        return new self(null,$state['request_id'],$state['research_mode'],$state,$nonce);
    }

    public function stream_state(): array {
        return [$this->binding, $this->phase, $this->indexed_stream];
    }

    public static function fresh_session(int $account,string $session,string $nonce):void {
        self::check($account!==0 && $session!=='' && $nonce!=='' && BackendSetup::site());
        if ($account < 0) {
            clear_draft_option_cache(WebsiteSettings::OPTION);
            self::check(GuestResearch::id()===$account && hash_equals($session, GuestResearch::session()) &&
                GuestResearch::verify($nonce));
            return;
        }
        self::check(get_current_user_id()===$account);
        // Clear identity/config caches before obtaining fresh default WP session proof.
        clean_user_cache($account);
        wp_cache_delete($account,'user_meta');
        $roles=wp_roles();self::check($roles->use_db===true);
        foreach([$roles->role_key,Organization::OPTION,ScopePolicy::OPTION,ResearchDate::OPTION,WebsiteSettings::OPTION,'tcrc_ca_indexed_research'] as $name)wp_cache_delete($name,'options');
        wp_cache_delete('alloptions','options');wp_cache_delete('notoptions','options');
        $roles->for_site(get_current_blog_id());
        $manager=\WP_Session_Tokens::get_instance($account);
        self::check(get_class($manager)==='WP_User_Meta_Session_Tokens'&&hash_equals($session,wp_get_session_token())&&
            wp_validate_auth_cookie('','logged_in')===$account&&$manager->verify($session)&&wp_verify_nonce($nonce,'wp_rest')!==false);
        $u=get_userdata($account);
        self::check($u instanceof \WP_User && Policy::permits(facts_for_user($u), 'standard'));
    }
    public static function research_roles(array $facts): array {
        if (!empty($facts['guest'])) return ['guest'];
        if (empty($facts['administrator'])) return ['registered'];
        $roles = array_values($facts['roles']);
        sort($roles, SORT_STRING);
        return $roles;
    }

    private function session_check():void {
        self::check(!$this->closed&&self::now()<$this->deadline);
        self::fresh_session($this->account,$this->session,$this->nonce);
    }
    private function local_snapshot():array {
        $this->session_check();
        $r=new \WP_REST_Request('POST','/'.API.'/evidence');
        $r->set_header('Content-Type','application/json');$r->set_body($this->body);
        // Screen on initial submission. Subsequent phases recheck the bound request and current access.
        $p=request_payload($r,!isset($this->initial));self::check(is_array($p));
        $s=preview_snapshot($this->account,true);
        self::check(is_array($s['facts']??null)&&($s['facts']['user_id']??null)===$this->account&&
            Policy::permits($s['facts'],$p['mode'])&&
            SourceSelection::permits($p,$s['available'])&&is_array($s['context'])&&
            ResearchDate::revision($s['context'])===$p['context']['revision']);
        $wire=PublishedResearch::prepare($p,$s['available']);
        $roles=self::research_roles($s['facts']);
        $subject=['account'=>$this->account,'roles'=>$roles,'modes'=>['standard']];
        $policy=profile_policy_snapshot();
        $hybrid=PublishedResearch::indexed_settings($this->research_mode);
        $terms=Organization::question_terms($s['organization'],$p['question']);
        if($terms)$wire['terminology']=$terms;
        if($hybrid!==null)$wire['evidence_budget']=$hybrid['evidence_budget'];
        // Keep local configuration details inside PHP. Only a digest and the
        // minimal ledger subject are returned.
        $s['organization']=ScopePolicy::binding($s['organization']);
        $s['available']=array_column($s['available'],'id');
        $binding=['state'=>$s,'request'=>$p,'subject'=>$subject,'policy'=>$policy,'hybrid'=>$hybrid];
        $revision=self::digest($binding);
        return ['p'=>$p,'wire'=>$wire,'subject'=>$subject,'policy'=>$policy,'revision'=>$revision,'hybrid'=>$hybrid];
    }
    private function read():array {
        $before=$this->local_snapshot();
        $evidence=PublishedResearch::fetch($before['wire']);
        // Recheck after retrieval, including cookie/session, roles, scope and
        // saved instruction row. Not a DB lock or atomic revocation lease.
        $after=$this->local_snapshot();self::check($after===$before);
        $snapshot=['schema'=>1,'request_id'=>$this->request_id,'mode'=>$before['p']['mode'],
            'question'=>$before['p']['question'],'subject'=>$before['subject'],'revision'=>$before['revision'],
            'evidence'=>$evidence,'policy'=>$before['policy']];
        if($before['hybrid']!==null && isset($evidence['snapshot'])){
            $snapshot['schema']=2;
            $snapshot['hybrid']=$before['hybrid'];
            $snapshot['work']=$before['wire'];
        }
        return $snapshot;
    }
    public function initial():array {self::check(!$this->closed&&$this->phase===0);return $this->initial;}
    public function respond(array $challenge):array {
        try {
            self::check(!$this->closed&&isset(self::PHASES[$this->phase])&&self::keys($challenge,['schema','phase','nonce','binding','mode','collection'])&&
                $challenge['schema']===1&&$challenge['phase']===self::PHASES[$this->phase]&&self::hex($challenge['nonce'])&&!in_array($challenge['nonce'],$this->nonces,true)&&
                $challenge['mode']===$this->initial['mode']&&$challenge['collection']===$this->initial['evidence']['collection']&&
                $this->initial['evidence']['status']==='candidate_evidence');
            $b=$challenge['binding'];
            self::check(self::keys($b,['request_id','profile_identity','request_sha256','count_sha256','evidence_sha256','citations_sha256'])&&
                $b['request_id']===$this->request_id&&$b['evidence_sha256']===self::digest($this->initial['evidence']));
            foreach(['profile_identity','request_sha256','count_sha256','evidence_sha256','citations_sha256'] as $k)self::check(self::hex($b[$k]));
            if($this->binding!==null)self::check($b===$this->binding);
            $fresh=$this->read();self::check($fresh===$this->initial);
            $this->binding=$b;$this->nonces[]=$challenge['nonce'];++$this->phase;
            return ['schema'=>1,'challenge'=>$challenge,'subject'=>$fresh['subject'],'revision'=>$fresh['revision'],'policy'=>$fresh['policy']];
        }catch(\Throwable $e){$this->closed=true;throw new \RuntimeException('Research authority unavailable.');}
    }
    public function respond_indexed(array $challenge):array {
        try{
            $this->indexed_stream=true;
            $phases=self::INDEXED_PHASES;
            $selector_phases=[];
            foreach (ProfileResearchChannel::semantic_schedule($this->initial['hybrid']['configuration']) as $task) {
                $selector_phases[]='before_'.$task.'_count';
                $selector_phases[]='before_'.$task.'_claim';
            }
            array_splice($phases,2,0,$selector_phases);
            // Exact guest lookups reserve only the answer in the staged ledger.
            if ($this->phase === 0 && $this->account < 0 && ($challenge['phase'] ?? null) === 'before_direct_reserve') {
                $this->phase = 1 + count($selector_phases);
                $phases[$this->phase] = 'before_direct_reserve';
            }
            if (($phases[$this->phase]??null)==='before_refinement_count' &&
                ($challenge['phase']??null)==='before_indexed_count') $this->phase+=2;
            self::check(!$this->closed && $this->initial['schema']===2 &&
                self::keys($challenge,['schema','phase','nonce','request_id','target','binding','evidence']) &&
                $challenge['schema']===2 && $challenge['request_id']===$this->request_id &&
                $challenge['phase']===($phases[$this->phase]??null) &&
                self::hex($challenge['target']) && self::hex($challenge['nonce']) &&
                !in_array($challenge['nonce'],$this->nonces,true));
            $fresh=$this->read();self::check($fresh===$this->initial);
            if(str_ends_with($challenge['phase'],'_count') &&
                $challenge['phase']!=='before_indexed_count')
                $this->semantic_target=$challenge['target'];
            if(str_ends_with($challenge['phase'],'_claim')&&
                !in_array($challenge['phase'],['before_embedding_claim','before_answer_claim'],true)){
                self::check($challenge['target']===$this->semantic_target);
                $this->semantic_target=null;
            }
            if($challenge['phase']==='before_indexed_count'){
                $evidence=PublishedResearch::validate($challenge['evidence'],$fresh['work'],$fresh['hybrid']['evidence_budget']);
                $binding=$challenge['binding'];
                self::check($evidence['status']==='candidate_evidence' &&
                    $evidence['snapshot']===$fresh['evidence']['snapshot'] &&
                    $evidence['circumstances']===$fresh['evidence']['circumstances'] &&
                    self::keys($binding,['request_id','profile_identity','request_sha256','count_sha256','evidence_sha256','citations_sha256']) &&
                    $binding['request_id']===$this->request_id && $challenge['target']===self::digest($binding) &&
                    $binding['evidence_sha256']===self::digest($evidence));
                foreach(['profile_identity','request_sha256','count_sha256','evidence_sha256','citations_sha256'] as $key)
                    self::check(self::hex($binding[$key]));
                $this->indexed_evidence=$evidence;
                $this->binding=$binding;
            }else{
                self::check($challenge['binding']===null && $challenge['evidence']===null &&
                    ($this->binding===null || $challenge['target']===self::digest($this->binding)));
            }
            $this->nonces[]=$challenge['nonce'];++$this->phase;
            if($challenge['phase']==='before_disclosure')$this->indexed_disclosure=true;
            return ['schema'=>2,'challenge_sha256'=>self::digest($challenge),'subject'=>$fresh['subject'],
                'revision'=>$fresh['revision'],'policy'=>$fresh['policy'],'hybrid'=>$fresh['hybrid']];
        }catch(\Throwable $e){$this->close();throw new \RuntimeException('Indexed research authority unavailable.');}
    }
    public function selected_evidence():array {
        return $this->indexed_evidence??$this->initial['evidence'];
    }
    public function indexed_disclosure_authorized():bool {
        return !$this->closed && $this->indexed_disclosure && $this->indexed_evidence!==null;
    }
    public function confirm_disclosure(array $binding):void {
        try {
            self::check(!$this->closed && $binding===$this->binding &&
                ($this->indexed_evidence===null?$this->phase===count(self::PHASES):$this->indexed_disclosure_authorized()));
            self::check($this->read()===$this->initial);
        }catch(\Throwable $e){throw new \RuntimeException('Research authority unavailable.');}
        finally{$this->closed=true;}
    }
    public function close():void {$this->closed=true;}
    public function __debugInfo():array {return ['state'=>'private research authority'];}
    public function __serialize():array {throw new \RuntimeException('Research authority unavailable.');}
    public function __unserialize(array $data):void {throw new \RuntimeException('Research authority unavailable.');}
    private function __clone(){}
}
