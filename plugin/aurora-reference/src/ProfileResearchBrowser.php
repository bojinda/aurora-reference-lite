<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;
require_once __DIR__.'/ProfileResearchAuthority.php';

/** Ordinary Standard research. Browser input supplies a question and a retry
 * identity, never a profile, account, key, socket, or operator approval. */
final class ProfileResearch {
    public static function enabled():bool {
        return HostedResearch::enabled();
    }
    public static function request_id(int $account,string $client):string {
        if($account===0||preg_match('/\A[a-f0-9]{32}\z/D',$client)!==1)throw new \InvalidArgumentException('Invalid request identity.');
        return substr(hash('sha256','tcrc-profile-research-v1:'.$account.':'.$client),0,32);
    }
    private static function prepare(\WP_REST_Request $r):array {
        if (!self::enabled() || $r->get_method()!=='POST' || !$r->is_json_content_type() || strlen($r->get_body())>16384)
            throw new \InvalidArgumentException('Invalid research request.');
        $raw=$r->get_json_params();
        if (!is_array($raw) || !is_string($raw['request_id']??null) ||
            preg_match('/\A[a-f0-9]{32}\z/D',$raw['request_id'])!==1)
            throw new \InvalidArgumentException('Invalid research request.');
        $client=$raw['request_id'];
        $mode=ResearchModes::site_default();
        if (array_key_exists('research_mode',$raw)) {
            if (!ResearchModes::override_allowed($r) || !ResearchModes::valid($raw['research_mode']))
                throw new \InvalidArgumentException('Research mode override was not accepted.');
            $mode=$raw['research_mode'];
        }
        unset($raw['request_id'],$raw['research_mode']);
        $internal=new \WP_REST_Request('POST','/'.API.'/evidence');
        $internal->set_header('Content-Type','application/json');
        foreach (['X-WP-Nonce','X-Aurora-Guest'] as $header) $internal->set_header($header,$r->get_header($header));
        $internal->set_body(json_encode($raw,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES));
        return [$internal,request_payload($internal),$client,$mode];
    }
    public static function permission(\WP_REST_Request $r){
        if (!self::enabled()) return preview_unavailable();
        $base=authorize_research_request($r);
        if (is_wp_error($base)) return $base;
        try { [$internal,$p]=self::prepare($r); }
        catch (\Throwable $e) { return new \WP_Error('tcrc_ca_invalid_request','The research request was not accepted.',['status'=>400]); }
        if (is_wp_error($p)) return $p;
        $allowed=research_permission($internal);
        if ($allowed===true && !SourceSelection::permits($p,PublishedResearch::collections(available_collections(facts()))))
            return new \WP_Error('tcrc_ca_forbidden','Research access is unavailable for this collection.',['status'=>403]);
        return $allowed;
    }
    private static function response(array $p,string $client,string $status,string $usage,string $message,
                                     ?string $collection=null,array $claims=[],array $sources=[]):array {
        return ['schema'=>1,'provider'=>'openai','request_id'=>$client,'mode'=>$p['mode'],'research_mode'=>$p['research_mode'],
            'agreement'=>$p['agreement']??null,'source_scope'=>$p['source_scope']??null,'context'=>$p['context'],
            'terminology'=>$p['terminology']??[],
            'resolved_collection'=>$collection,
            'status'=>$status,'usage'=>$usage,'message'=>$message,'claims'=>$claims,'sources'=>$sources];
    }
    public static function run(\WP_REST_Request $r) {
        $allowed=self::permission($r);
        if (is_wp_error($allowed)) return $allowed;
        [$internal,$p,$client,$mode]=self::prepare($r);
        $p['research_mode']=$mode;
        $authority=null;
        $entered=false;
        $started=hrtime(true)/1e9;
        try {
            $rid=self::request_id(research_account(),$client);
            $authority=ProfileResearchAuthority::open($internal,$rid,$mode);
            $initial=$authority->initial();
            $evidence=$initial['evidence'];
            $p['terminology']=$evidence['terminology']??[];
            if ($initial['schema']===1 && ($evidence['status']==='scope_too_broad' ||
                ($evidence['status']==='candidate_evidence' && isset($evidence['snapshot']) &&
                 !ProfileResearchChannel::published_request_fits($initial))))
                return self::response($p,$client,'scope_too_broad','free',
                    'The matching source text is too large for one request. Narrow the research scope or ask about a more specific provision.');
            if ($initial['schema']===1 && $evidence['status']!=='candidate_evidence')
                return self::response($p,$client,$evidence['status'],'free',PublishedResearch::refusal_message($evidence));
            $entered=true;
            return HostedResearch::start($r,$authority,$p,$client,$started);
        } catch (\Throwable $e) {
            return self::response($p,$client,$entered?'unconfirmed':'refused',$entered?'unconfirmed':'free',
                $entered?'The request outcome could not be confirmed. Check recorded usage before asking again.':
                    'Research access or settings changed. Refresh the page before asking again.');
        } finally { if ($authority!==null) $authority->close(); }
    }

    public static function complete(array $result,array $p,string $client,array $initial,
                                    ProfileResearchAuthority $authority):array {
        $evidence=$initial['evidence'];
        if($result['status']==='refused'){
            if($result['reason']==='unavailable' && $evidence['status']!=='candidate_evidence')
                return self::response($p,$client,$evidence['status'],'free',PublishedResearch::refusal_message($evidence));
            $scope=HostedResearch::limit_scope($result['reason']);
            $message=match($result['reason']){
                'guest_throttled'=>'Too many requests right now. Wait a minute and try again.',
                'guest_busy'=>'The assistant is busy. Wait a moment and try again.',
                'paused'=>'Research is paused. Enable it from setup or Settings before asking a question.',
                'openai_answer_model_unavailable','openai_evidence_model_unavailable','openai_embedding_model_unavailable',
                'site_daily_limit','query_policy_review_required','funding_openai_not_authorized',
                'funding_openai_project_changed','provider_funding_not_authorized'=>ManagedProviderAdmin::message($result['reason']),
                'spending_limit'=>'The remaining site budget cannot cover this mode’s reservation. Ask an administrator to review the site’s usage limits.',
                'profile_changed'=>'Enable the reviewed research modes from setup or Settings.',
                'embedding_query_limit'=>'The question exceeds 1,024 embedding tokens. Shorten it and ask again.',
                'evidence_limit'=>'The complete source evidence exceeds the request limit. Narrow the question or ask about a more specific provision.',
                'input_count_unavailable'=>'The answer provider could not confirm the input size. Generation did not start.',
                'provider_unavailable'=>'OpenAI could not complete this request. Check OpenAI connection status in Settings.',
                default=>'Research is unavailable. Check setup, the current index and OpenAI connection status.'};
            if (str_starts_with($result['reason'], 'local_embedding_')) {
                $message = manage() ? ManagedProviderAdmin::message($result['reason'])
                    : 'Local search could not run. Contact an administrator.';
            }
            $availability=$scope!==null ? 'limit' :
                (in_array($result['reason'],['paused','profile_changed','provider_unavailable','unavailable'],true) ? 'unavailable' : null);
            return self::response($p,$client,'refused','free',$message)
                + ($availability===null ? [] : ['availability'=>$availability])
                + ($scope===null ? [] : ['limit_scope'=>$scope]);
        }
        if($result['status']==='settled_withheld'){
            $message=match($result['reason']??'unavailable'){
                'evidence_limit'=>'The complete source evidence exceeds the request limit. Narrow the question or ask about a more specific provision.',
                'input_count_unavailable'=>'The answer provider could not confirm the input size. Generation did not start.',
                'provider_unavailable'=>isset($initial['hybrid']['configuration'])
                    ? 'The answer provider is temporarily unavailable. Completed research stages used your allowance.'
                    : 'The answer provider is temporarily unavailable. Only the completed search used your allowance.',
                'semantic_diagnostic_invalid'=>'The source selector did not return a valid selection. Completed research stages used your allowance.',
                'semantic_diagnostic_unconfirmed'=>'The source selector usage needs accounting review. Contact an administrator before asking again.',
                'semantic_count_unavailable','semantic_provider_unavailable'=>'The source selector was unavailable. Completed research stages used your allowance.',
                'semantic_diagnostic_limit','semantic_protection_does_not_fit','semantic_refinement_does_not_fit'=>'The source selector could not fit the complete evidence. Narrow the question or ask about a more specific provision.',
                'provider_incomplete'=>'The provider returned an incomplete answer.',
                'provider_refusal'=>'The provider declined to generate an answer.',
                'provider_failed','provider_cancelled'=>'The provider ended the request without a complete answer.',
                default=>'No answer is available for disclosure. Check the current publication and your access before asking again.'};
            return self::response($p,$client,'withheld','settled',$message);
        }
        if($result['status']!=='settled')
            return self::response($p,$client,$result['status'],'unconfirmed','The answer could not be returned and the request may have used your allowance. Contact an administrator before submitting it again.');
        $evidence=$authority->selected_evidence();
        $p['terminology']=$evidence['terminology']??[];
        if($result['answer']['status']==='insufficient_evidence')
            return self::response($p,$client,'insufficient_evidence','settled','I could not find enough supporting text in the supplied excerpts to answer reliably.');
        [$claims,$sources]=self::cited_answer($result['answer']['claims'],$evidence['evidence']);
        if(isset($evidence['snapshot'])){
            foreach($sources as &$source){
                $source['snapshot']=$evidence['snapshot'];$source['as_of']=$evidence['as_of'];
                $source['seal']=PublishedResearch::seal(research_account(),$evidence['collection'],$p['context'],
                    $source['citation_id'],$source['snapshot'],$source['as_of']);
                $source=PublishedResearch::with_original_link($source);
            }
            unset($source);
        }
        $answer=self::response($p,$client,'answer','settled','Verify the cited source wording.',$evidence['collection'],$claims,$sources);
        return $answer;
    }

    public static function handle(\WP_REST_Request $r){
        $result=self::run($r);
        return is_wp_error($result)?$result:rest_ensure_response($result);
    }
    /** Map already validated claim handles to their original authorized sources.
     * This is deterministic presentation only, after the final disclosure check. */
    private static function cited_answer(array $answerClaims,array $evidence):array {
        $handles=[];$original=[];
        foreach($evidence as $n=>$source){
            $handles['E'.($n+1)]=$source['citation_id'];$original[$source['citation_id']]=$source;
        }
        $claims=[];$sources=[];
        foreach($answerClaims as $claim){
            $ids=[];
            foreach($claim['citations'] as $handle){
                $sourceId=$handles[$handle];$ids[]=$sourceId;$sources[$sourceId]=$original[$sourceId];
            }
            $claims[]=['text'=>$claim['text'],'citations'=>$ids];
        }
        return [$claims,array_values($sources)];
    }
}
