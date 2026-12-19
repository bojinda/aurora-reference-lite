<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** Evidence adapter for the authorized private publication. */
final class PublishedResearch {
    public const INDEXED_OPTION='tcrc_ca_indexed_research';
    public const MAX_EVIDENCE=32;
    // Stable Portable Backup field for matched predecessors. It does not configure Lite Asks.
    public const INDEXED_DEFAULTS=['model'=>'text-embedding-3-small','evidence_budget'=>24];
    public static function indexed():bool {
        return self::configured();
    }
    public static function indexed_settings(string $mode = ResearchModes::DEFAULT):array {
        return ResearchModes::settings($mode);
    }
    public static function retired_indexed_settings($settings): bool {
        if(!is_array($settings)) return false;
        if(($settings['model']??null)==='minilm-l6-v2') return true;
        $config=$settings['configuration']??[];
        if(!is_array($config)) return false;
        if(($config['reranking']??'off')!=='off') return true;
        foreach(['semantic_protection_model','semantic_refinement_model'] as $field) {
            $model=$config[$field]??null;
            if(is_string($model) && (str_starts_with($model,'claude-') || str_starts_with($model,'ollama:'))) return true;
        }
        return false;
    }
    public static function configured():bool {
        return BackendSetup::site();
    }
    public static function collections(array $available):array {
        return array_values(array_filter($available, static fn($c)=>!str_starts_with($c['id'],'synthetic-')));
    }
    public static function prepare(array $p,array $available):array {
        $available=self::collections($available);
        $allowed=authorize('standard')===true;
        if(!$allowed || $p['mode']!=='standard' || !SourceSelection::permits($p,$available))
            throw new \RuntimeException('Published scope unavailable.');
        $config=research_date_config();
        if(!is_array($config) || ResearchDate::revision($config)!==$p['context']['revision'])
            throw new \RuntimeException('Research context changed.');
        return ['collections'=>array_column($available,'id'),'selected'=>$p['agreement']??null,
            'selections'=>[],'as_of'=>$p['context']['date']?:wp_date('Y-m-d'),'question'=>$p['question'],
            'context_revision'=>ResearchDate::revision($config),
            'dimensions'=>[]]+(($document=SourceSelection::document($p))===null?[]:['document'=>$document]);
    }

    /** Free retrieval outcomes remain distinct from provider refusals. */
    public static function refusal_message(array $result):string {
        return match($result['reason']??null){
            'scope_review_required'=>'An administrator needs to complete publication review for this collection.',
            'ambiguous_collection'=>'More than one permitted collection could apply. Choose the agreement you want to research.',
            'ambiguous_locator'=>'This provision label identifies more than one passage group in the selected source. An administrator needs to review the locator index against the original document.',
            'ambiguous_range'=>'This expression could identify one provision or a range. Spell out the endpoints or specify the single provision.',
            'unsupported_range'=>'The range could not be verified within one source. List the exact provision labels or ask about one at a time.',
            'heading_content_unavailable'=>'The heading was found, but the following provision could not be verified in the applicable source.',
            'mixed_issue_limit'=>'Ask for the provision together with one independent question at a time.',
            'ambiguous_heading'=>'Several applicable source sections have this heading. Include a section label or the distinguishing circumstances.',
            'incomplete_locator_expression'=>'Part of this reference could not be read safely. Write out each complete provision label and try again.',
            'unsupported_locator'=>'This reference format could not be resolved. Check the exact provision label in the original document.',
            'locator_not_found'=>'That exact provision was not found in the applicable published sources. Check its label in the original document.',
            'evidence_limit'=>'The complete provision and its required context exceed one request. Ask about a narrower subparagraph or condition.',
            'retired_applicability'=>'A predecessor publication uses applicability restrictions. Review it in the previous matched release.',
            'required_source_unavailable'=>'A required part of this provision is unavailable in the applicable published sources. An administrator needs to review its source relationships.',
            default=>match($result['status']??null){
                'unresolved_reference'=>'The complete reference could not be resolved. Check the identifier in the original.',
                'clarification_required'=>'The applicable evidence could not be selected unambiguously. Specify the provision or ask an administrator to inspect the source index.',
                default=>'No matching published passage was found for this scope, circumstances and date.'
            }
        };
    }
    private static function hash($v):bool {
        return is_string($v) && preg_match('/\A[a-f0-9]{64}\z/D',$v)===1;
    }
    public static function item($e):bool {
        return is_array($e) && is_string($e['revision_id']??null) && is_string($e['locator']??null) &&
            ($e['citation_id']??null)===$e['revision_id'].':'.$e['locator'] &&
            is_string($e['excerpt']??null) && self::hash($e['file_sha256']??null) &&
            self::hash($e['original_sha256']??null) && hash('sha256',$e['excerpt'])===($e['excerpt_sha256']??null) && self::heading_path($e);
    }
    private static function heading_path(array $e):bool {
        $path=array_key_exists('heading_path',$e)?$e['heading_path']:[];
        if(!is_array($path)||!array_is_list($path)||count($path)>12)return false;
        $end=-1;
        foreach($path as $heading){
            if(!is_array($heading)||count($heading)!==5)return false;
            $id=$heading['citation_id']??null;$occurrence=$heading['occurrence']??null;
            $chars=$heading['chars']??null;$text=$heading['text']??null;$pages=$heading['physical_pages']??null;
            $prefix=$e['revision_id'].':';
            if(!is_string($id)||!str_starts_with($id,$prefix)||
                !preg_match('/\A[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\z/',substr($id,strlen($prefix)))||
                !is_string($occurrence)||!preg_match('/\A[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\z/',$occurrence)||
                !is_array($chars)||array_keys($chars)!==[0,1]||!is_int($chars[0])||!is_int($chars[1])||
                $chars[0]<0||$chars[0]<$end||$chars[1]<=$chars[0]||
                !is_string($text)||trim($text)!==$text||preg_match('/[\p{C}\p{Z}]/u',str_replace(["\t",' '],'',$text))!==0||
                ($length=preg_match_all('/./us',$text))<1||$length>160||$length!==$chars[1]-$chars[0]||
                !is_array($pages)||!array_is_list($pages)||count($pages)>1||
                ($pages&&(!is_int($pages[0])||$pages[0]<1||$pages[0]>1000)))return false;
            $end=$chars[1];
        }
        return true;
    }
    /** Presentation metadata, applied only after the published source is authorized. */
    public static function with_original_link(array $source):array {
        $links=get_option('tcrc_ca_original_documents',[]);
        $entry=is_array($links)?($links[$source['revision_id']]??null):null;
        $url=is_array($entry)?($entry['url']??null):null;
        if(!is_string($url)||strlen($url)>2048||preg_match('/[\x00-\x20\x7f\\\\]/',$url)!==0||
            !self::hash($entry['sha256']??null)||!hash_equals($source['original_sha256'],$entry['sha256'])||
            filter_var($url,FILTER_VALIDATE_URL)===false)return $source;
        $parts=wp_parse_url($url);
        if(strtolower($parts['scheme']??'')==='https'&&!empty($parts['host'])&&
            !array_intersect(['user','pass','query','fragment'],array_keys($parts)))$source['original_url']=$url;
        return $source;
    }
    public static function fetch(array $wire):array {
        $r=DocumentIntakeAdmin::published_call($wire,false);
        if($r===['missing'=>true])return ['status'=>'no_match','collection'=>null,'evidence'=>[],'as_of'=>$wire['as_of']];
        return self::validate($r,$wire,$wire['evidence_budget']??12);
    }
    public static function validate(array $r,array $wire,int $limit):array {
        if($limit<1 || $limit>self::MAX_EVIDENCE || !is_array($r) || !self::hash($r['snapshot']??null) || ($r['as_of']??null)!==$wire['as_of'] ||
           ($r['terminology']??[])!=($wire['terminology']??[]) || ($r['circumstances']??null)!==[] || array_key_exists('rule_evidence',$r) || !is_array($r['evidence']??null))
            throw new \RuntimeException('Published evidence unavailable.');
        if(in_array($r['status'],['no_match','clarification_required','unresolved_reference','scope_too_broad'],true) &&
            $r['collection']===null && $r['evidence']===[])return $r;
        if($r['status']!=='candidate_evidence' || !in_array($r['collection'],$wire['collections'],true) ||
           ($wire['selected']!==null && $wire['selected']!==$r['collection']) ||
           !$r['evidence'] || count($r['evidence'])>$limit)throw new \RuntimeException('Invalid evidence scope.');
        $seen=[];
        foreach($r['evidence'] as $e){
            if(!self::item($e)||isset($seen[$e['citation_id']]))throw new \RuntimeException('Invalid published excerpt.');
            $seen[$e['citation_id']]=true;
        }
        return $r;
    }
    public static function preview(\WP_REST_Request $request) {
        $allowed = research_permission($request);
        if (is_wp_error($allowed)) return $allowed;
        $payload = request_payload($request);
        if (is_wp_error($payload)) return $payload;
        $account = research_account();
        $session = research_session();
        $nonce = research_nonce($request);
        $current = static function () use ($account, $session, $nonce, $request, $payload) {
            ProfileResearchAuthority::fresh_session($account, $session, $nonce);
            if (research_permission($request) !== true) throw new \RuntimeException('Scope unavailable.');
            return self::prepare($payload, available_collections(facts()));
        };
        try {
            $wire = $current();
            $result = self::fetch($wire);
            if ($current() !== $wire) return preview_unavailable();
            $sources = [];
            foreach ($result['evidence'] as $source) {
                $source['snapshot'] = $result['snapshot'];
                $source['as_of'] = $result['as_of'];
                $source['seal'] = self::seal($account, $result['collection'], $payload['context'],
                    $source['citation_id'], $source['snapshot'], $source['as_of']);
                $sources[] = $source;
            }
            return rest_ensure_response(['provider'=>'published_evidence','mode'=>'standard',
                'agreement'=>$payload['agreement']??null, 'source_scope'=>$payload['source_scope']??null,
                'resolved_collection'=>$result['collection'], 'evidence_status'=>$result['status'],
                'answer'=>$sources ? 'Verified excerpts from the reviewed publication.' : self::refusal_message($result),
                'context'=>$payload['context'], 'sources'=>$sources, 'api_cost_usd'=>0]);
        } catch (\Throwable $error) {
            return preview_unavailable();
        }
    }

    public static function download_pdf(): void {
        if (!defined('TCRC_CA_BACKEND_RELEASE') || !BackendSetup::site() ||
            wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST' || authorize('standard')!==true) wp_die('Access denied.', '', ['response'=>403]);
        $raw = wp_unslash($_POST['citation'] ?? '');
        if (!is_string($raw)) $raw='';
        $nonce = wp_unslash($_POST['_wpnonce'] ?? '');
        if (!is_string($nonce)) $nonce='';
        $citation = strlen($raw) <= 16384 ? json_decode($raw, true, 16) : null;
        $verified = is_user_logged_in() ? wp_verify_nonce($nonce, 'wp_rest') : GuestResearch::verify($nonce);
        if (!is_array($citation) || !$verified)
            wp_die('Source unavailable.', '', ['response'=>403]);
        $request = new \WP_REST_Request('POST', '/'.API.'/citation');
        $request->set_header(is_user_logged_in() ? 'X-WP-Nonce' : 'X-Aurora-Guest', $nonce);
        $pdf = self::reopen($request, $citation, true);
        if (!is_string($pdf)) wp_die('Source unavailable.', '', ['response'=>404]);
        nocache_headers();
        header('Cache-Control: private, no-store, max-age=0', true);
        header('Content-Type: application/pdf');
        header('Content-Disposition: inline; filename="verified-source.pdf"');
        header('X-Content-Type-Options: nosniff');
        header('Content-Length: '.strlen($pdf));
        echo $pdf;
        exit;
    }

    // Seal the exact historical citation and context for the account that received it.
    public static function seal($account,$collection,$context,$id,$snapshot,$date):string {
        $source = [$account,$collection,$context,$id,$snapshot,$date];
        if ($account < 0) $source[] = GuestResearch::session();
        return hash_hmac('sha256',wp_json_encode($source),wp_salt('auth'));
    }
    public static function reopen(\WP_REST_Request $r,array $raw, bool $pdf = false){
        $missing=static fn()=>new \WP_Error('tcrc_ca_source_unavailable','This exact source is unavailable.',['status'=>404]);
        if(!self::configured() || authorize('standard')!==true || count($raw)!==7 ||
            !self::hash($raw['snapshot']??null) || !self::hash($raw['seal']??null) ||
            !is_string($raw['as_of']??null) || !is_string($raw['citation_id']??null) ||
            ($raw['mode']??null)!=='standard' || !is_string($raw['agreement']??null) ||
            !is_array($raw['context']??null))return $missing();
        $id=research_account();
        $current=research_date_config();
        if(!is_array($current))return $missing();
        $context=$raw['context'];
        if(count($context)!==3 || !is_string($context['revision']??null) || !is_array($context['selections']??null) ||
           !is_string($context['date']??null))return $missing();
        // The original seal uses the normalized submission's field order.
        $signed=['revision'=>$context['revision'],'selections'=>$context['selections'],'date'=>$context['date']];
        if(!hash_equals(self::seal($id,$raw['agreement'],$signed,$raw['citation_id'],$raw['snapshot'],$raw['as_of']),$raw['seal'])){
            $signed=ResearchDate::normalize($signed,$current);
            if(!$signed || !hash_equals(self::seal($id,$raw['agreement'],$signed,$raw['citation_id'],$raw['snapshot'],$raw['as_of']),$raw['seal']))return $missing();
        }
        $p=$raw;
        $p['context']['revision']=ResearchDate::revision($current);
        $p['context']['selections']=[];
        unset($p['citation_id'],$p['snapshot'],$p['seal'],$p['as_of']);
        $p['question']='Reopen published citation';
        $internal=new \WP_REST_Request('POST','/'.API.'/evidence');
        $internal->set_header('Content-Type','application/json');$internal->set_body(wp_json_encode($p));
        $id=research_account();$session=research_session();$nonce=research_nonce($r);
        $authorize=static function()use($id,$session,$nonce,$internal){
            ProfileResearchAuthority::fresh_session($id,$session,$nonce);
            if(research_permission($internal,false)!==true)throw new \RuntimeException('Scope unavailable.');
            $p=request_payload($internal,false);
            $s=preview_snapshot($id,true);
            if(($s['facts']['user_id']??null)!==$id ||
               !Policy::permits($s['facts'],'standard') ||
               !is_array($s['context']) || ResearchDate::revision($s['context'])!==$p['context']['revision'])
                throw new \RuntimeException('Research access changed.');
            return [$p,self::prepare($p,$s['available'])];
        };
        try{
            $authority = $authorize();
            $wire = $authority[1];
            unset($wire['question']);
            foreach(['as_of','snapshot','citation_id'] as $key)$wire[$key]=$raw[$key];
            if ($pdf) {
                $original = DocumentIntakeAdmin::published_pdf($wire);
                return ($original['code'] ?? null) === 200 && $authorize() === $authority
                    ? $original['original'] : $missing();
            }
            $result=DocumentIntakeAdmin::published_call($wire,true);
            if ($authorize() !== $authority) return $missing();
            if($result===['missing'=>true])return $missing();
            if(!self::item($result['evidence']??null) || $result['snapshot']!==$wire['snapshot'] ||
                $result['as_of']!==$wire['as_of'] || $result['collection']!==$wire['selected'] ||
                $result['evidence']['citation_id']!==$wire['citation_id'])return preview_unavailable();
            return rest_ensure_response($result);
        }catch(\Throwable $e){return $missing();}
    }
}

if (defined('TCRC_CA_BACKEND_RELEASE'))
    add_action('admin_post_'.BackendSetup::PDF, [PublishedResearch::class, 'download_pdf']);
if (defined('TCRC_CA_BACKEND_RELEASE'))
    add_action('admin_post_nopriv_'.BackendSetup::PDF, [PublishedResearch::class, 'download_pdf']);

function preview_unavailable(){return new \WP_Error('tcrc_ca_evidence_unavailable','The assistant is temporarily unavailable. Please try again later.',['status'=>503]);}
function preview_snapshot(int $id,bool $fresh=false): array {
    if($fresh){
        if ($id > 0) clean_user_cache($id);
        foreach([Organization::OPTION,ScopePolicy::OPTION,ResearchDate::OPTION,WebsiteSettings::OPTION] as $name)wp_cache_delete($name,'options');
        wp_cache_delete('alloptions','options');wp_cache_delete('notoptions','options');
    }
    $user = $id > 0 ? get_userdata($id) : null;
    $f = $user instanceof \WP_User ? facts_for_user($user) : ($id < 0 && $id === GuestResearch::id() ? facts() : []);
    return ['facts'=>$f,'organization'=>organization(),'scope'=>scope_policy(),'context'=>research_date_config(),'available'=>available_collections($f)];
}

function citation_reopen(\WP_REST_Request $request) {
    $allowed = authorize('standard');
    if (is_wp_error($allowed)) return $allowed;
    $citation = $request->get_json_params();
    if (!$request->is_json_content_type() || !is_array($citation))
        return new \WP_Error('tcrc_ca_invalid_citation','Invalid source request.',['status'=>400]);
    return PublishedResearch::reopen($request,$citation);
}
