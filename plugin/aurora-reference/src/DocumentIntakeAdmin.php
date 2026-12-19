<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;
require_once __DIR__.'/DocumentProcess.php';
require_once __DIR__.'/SettingsHelp.php';

/** Private development intake. A successful upload creates only a draft, not a grant. */
final class DocumentIntakeAdmin {
    private static ?string $editing=null;
    const SLUG='tcrc-document-intake';
    const ACTION='tcrc_ca_document_intake';
    const REVIEW='tcrc_ca_document_review';
    const LIBRARY_ORIGINAL='tcrc_ca_library_original';
    const ORIGINAL='tcrc_ca_document_original';
    const PUBLISH='tcrc_ca_publish_document';
    const CORRECTION='tcrc_ca_correct_document';
    const DELETE_DRAFT='tcrc_ca_delete_document_draft';
    const EMBEDDING_INDEX='tcrc_ca_embedding_index';
    const LIMIT=5*1024*1024;
    // Keep already accepted originals downloadable, even if they exceed the new upload limit.
    const ORIGINAL_LIMIT=16*1024*1024;
    public static function allowed():bool {
        return manage() && BackendSetup::config() !== null;
    }
    public static function id($value):bool {return is_string($value)&&preg_match('/\A[a-f0-9]{32}\z/D',$value)===1;}
    public static function metadata($post,$file,int $actor):?array {
        if(!is_array($post)||!is_array($file)||$actor<=0||!self::id($post['id']??null))return null;
        $title=$post['title']??null;$collection=$post['collection']??null;$processing=$post['processing']??null;
        if(!is_string($title)||$title!==trim($title)||$title===''||strlen($title)>200||preg_match('//u',$title)!==1||preg_match('/[\x00-\x1f\x7f]/',$title)!==0||
            !is_string($collection)||preg_match('/\A[a-z0-9][a-z0-9_-]{0,63}\z/D',$collection)!==1||str_starts_with($collection,'synthetic-')||
            !in_array($processing,['whole','structured'],true)||($file['error']??null)!==UPLOAD_ERR_OK||!is_string($file['name']??null)||!is_string($file['tmp_name']??null)||
            !is_int($file['size']??null)||$file['size']<=0||$file['size']>self::LIMIT)return null;
        $filename=$file['name'];
        if(strlen($filename)>200||preg_match('//u',$filename)!==1||preg_match('/[\x00-\x1f\x7f]/',$filename)!==0||str_contains($filename,'/')||str_contains($filename,'\\'))return null;
        $kind='.'.strtolower(pathinfo($filename,PATHINFO_EXTENSION));
        if(!in_array($kind,['.pdf','.md','.txt'],true)||($processing==='structured'&&$kind!=='.pdf'))return null;
        $meta=['id'=>$post['id'],'actor'=>$actor,'title'=>$title,'collection'=>$collection,'processing'=>$processing,'kind'=>$kind,'filename'=>$filename];
        $edition=$post['edition_of']??'';
        if (!is_string($edition) || ($edition!=='' && !self::edition_revision($edition))) return null;
        return $edition==='' ? $meta : $meta+['edition_of'=>$edition];
    }
    private static function edition_revision($value): bool {
        return is_string($value) && str_starts_with($value,'R-') && self::id(substr($value,2));
    }
    private static function call(string $method,string $suffix='',?array $meta=null,?string $data=null):?array {
        $review=$method==='POST'&&(str_ends_with($suffix,'/review')||str_ends_with($suffix,'/correction'));
        $delete=$method==='POST'&&str_ends_with($suffix,'/delete-draft');
        $review=$review||($method==='POST'&&str_ends_with($suffix,'/publish'));
        $publication=in_array($suffix,['/retrieve-published','/reopen-published'],true);
        $json=$review||$delete||$publication||str_ends_with($suffix,'/document-view');
        $success=$method==='POST'&&!$json?202:200;
        // Only these two internal publication reads cross the research boundary.
        $allowed=static fn()=>self::allowed() || ($publication && BackendSetup::site() && authorize('standard')===true);
        if(!$allowed())return null;
        $r=DocumentProcess::invoke($method,$suffix,$meta,$data);
        if($r===null||!$allowed())return null;
        if($review&&in_array($r['code'],[400,409],true))return ['review_error'=>match ($r['data']['error']??null) {
            'linked_passage'=>'linked_passage','retained_review'=>'retained_review','storage'=>'correction_storage','split_required'=>'split_required',
            'embedding_corpus_limit','embedding_index_token_limit','embedding_input_limit','embedding_body_limit'
                =>$r['data']['error'],
            default=>$r['code']===409?'stale_review':'invalid_review',
        }];
        if($delete&&$r['code']===409)return ['delete_error'=>$r['data']['error']??null];
        return $r['code']===$success?$r['data']:null;
    }
    public static function published_call(array $body,bool $reopen):?array {
        if(!PublishedResearch::configured())return null;
        // Keep arrays in PHP authority comparisons; encode the schema map as an
        // object even when this organization has no scalar circumstances.
        if(isset($body['dimensions']) && is_array($body['dimensions']))$body['dimensions']=(object)$body['dimensions'];
        return self::call('POST',$reopen?'/reopen-published':'/retrieve-published',$body);
    }
    public static function published_pdf(array $wire): ?array {
        if (!BackendSetup::site() || authorize('standard')!==true) return null;
        $wire['dimensions'] = (object) $wire['dimensions'];
        return DocumentProcess::invoke('POST', '/published-original', $wire);
    }
    public static function publication_compatibility(): bool {
        $reply=self::call('GET','/published-scopes');
        return is_array($reply['collections']??null) && !($reply['retired_applicability']??false);
    }
    private static function can_publish(string $collection):bool {
        return self::allowed() && (scope_policy()['publish']??false)
            && $collection===library_id(scope_policy());
    }
    /** Bind reviewed publication to the server's date settings. */
    public static function publication_scope_payload($post,array $config):?array {
        if(!is_array($post) || !ResearchDate::valid($config) ||
            ($post['scope_context_revision']??null)!==ResearchDate::revision($config))return null;
        if (array_key_exists('scope_choices',$post)) return null;
        return ['context_revision'=>ResearchDate::revision($config),'dimensions'=>[],'applicability'=>[]];
    }
    public static function publish():void {
        $post=wp_unslash($_POST);$job=$post['job']??null;$collection=$post['collection']??null;
        if(wp_unslash($_SERVER['REQUEST_METHOD']??null)!=='POST'||!self::id($job)||!is_string($collection)||
            !self::can_publish($collection))wp_die('Publication access denied.','',['response'=>403]);
        check_admin_referer(self::PUBLISH.'_'.$job);
        if(!self::version($post['version']??null)||($post['confirm']??null)!=='1')
            wp_die('Confirm the reviewed revision.','',['response'=>400]);
        $config=research_date_config();
        $scope=is_array($config)?self::publication_scope_payload($post,$config):null;
        if($scope===null || !is_string($post['active_snapshot']??null) ||
            ($post['active_snapshot']!=='' && !self::version($post['active_snapshot'])))
            wp_die('Review the collection and refresh this form before publishing.','',['response'=>400]);
        $reviewed=($post['reviewed']??null)==='1';
        $correcting=($post['correct_document']??null)==='1';
        $page=self::number($post['physical_page']??null,1,1000)??1;
        $current=self::call('GET','/'.$job.'/review/'.$page);
        if (($current['version']??null)!==$post['version'] || ($correcting &&
            (empty($current['published']) || ($current['correction_base']??null)!==$post['active_snapshot'])))
            wp_die('Review the current document again.','',['response'=>409]);
        $published=!empty($current['published']) && !$correcting;
        if (!$published && !$reviewed)
            wp_die('Confirm that the current draft needs no further corrections.','',['response'=>400]);
        $edges=[];
        if (isset($post['confirm_replacement'])) {
            foreach (['predecessor','successor'] as $field) {
                if (!is_string($post[$field]??null) ||
                    !preg_match('/\AR-[a-f0-9]{32}:[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\z/D',$post[$field]))
                    wp_die('Select both passages again.','',['response'=>400]);
            }
            $date=$post['replacement_date']??null;
            if (!is_string($date) || !preg_match('/\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z/D',$date))
                wp_die('Save a valid start date for the replacement document.','',['response'=>400]);
            $edges[]=['predecessor'=>$post['predecessor'],'successor'=>$post['successor'],'effective_from'=>$date];
        }
        $scope['dimensions']=(object)$scope['dimensions'];$scope['applicability']=(object)$scope['applicability'];
        $body=['version'=>$post['version'],'confirm'=>true,'collection'=>$collection,
            'replacements'=>$edges,'scope'=>$scope,
            'active_snapshot'=>$post['active_snapshot']===''?null:$post['active_snapshot']];
        if (isset($post['edition_of'])) {
            $date=$post['edition_date']??null;
            if (!self::edition_revision($post['edition_of']) || !is_string($date) ||
                preg_match('/\A\d{4}-\d{2}-\d{2}\z/D',$date)!==1 || $edges)
                wp_die('Confirm the predecessor edition and its replacement date.','',['response'=>400]);
            $body['edition']=['predecessor'=>$post['edition_of'],'effective_from'=>$date,
                              'confirm_same_date'=>($post['confirm_same_date']??null)==='1'];
        }
        $encoded=wp_json_encode($body);
        if(!is_string($encoded)||strlen($encoded)>6144)
            wp_die('The reviewed circumstances and replacement list are too large for this publication request. Reduce the replacement list or ask an administrator to simplify the configured choices.','',['response'=>400]);
        if ($correcting) {
            $body['correction']=true;
            try {
                $reply=BackendSetup::apply_document_correction($job,$body);
                $result=$reply['data']??null;
            } catch (RemovalNotice $error) {
                $result=['error'=>$error->reason];
            }
        } else {
            $result=self::call('POST','/'.$job.'/publish',$body);
        }
        $ok=($result['published']??null)===true;
        $notice=$ok?($correcting?(!empty($result['changed'])?'correction_applied':'correction_no_change'):'published'):
            match($result['review_error']??$result['error']??null){
                'stale_review'=>'review_stale','linked_passage'=>'linked_passage',
                'embedding_corpus_limit','embedding_index_token_limit','embedding_input_limit','embedding_body_limit'=>'publication_capacity',
                'accounting_not_paused','accounting_fault','accounting_reconciliation_required','accounting_outstanding',
                'research_result_pending','document_work_pending','correction_busy'=>$result['error'],
                'invalid_review','invalid_request'=>'publication_invalid',
                default=>'publication_unconfirmed'};
        wp_safe_redirect(self::url(['job'=>$job,'physical_page'=>self::number($post['physical_page']??null,1,1000)??1,'notice'=>$notice,
            'manage_document'=>$published || ($correcting && $ok)?'1':false,
            'correct_document'=>$correcting && !$ok?'1':false]));exit;
    }
    public static function url(array $args=[]):string {
        if (SetupWizard::rendering('documents') || SetupWizard::posted('documents'))
            return SetupWizard::url('documents',$args);
        return add_query_arg(['page'=>self::SLUG]+$args,admin_url('admin.php'));
    }
    public static function upload():void {
        if(!self::allowed()||wp_unslash($_SERVER['REQUEST_METHOD']??null)!=='POST')wp_die('Access denied.','',['response'=>403]);
        check_admin_referer(self::ACTION);
        $post=wp_unslash($_POST);$file=$_FILES['document']??null;
        $post['collection']=library_id(scope_policy());
        $meta=self::metadata($post,$file,get_current_user_id());
        if($meta===null||!is_uploaded_file($file['tmp_name'])){wp_safe_redirect(self::url(['notice'=>'invalid']));exit;}
        $data=@file_get_contents($file['tmp_name'],false,null,0,self::LIMIT+1);
        if(!is_string($data)||strlen($data)!==$file['size']||strlen($data)>self::LIMIT||!self::allowed()){
            wp_safe_redirect(self::url(['notice'=>'invalid']));exit;
        }
        $result=self::call('POST','',$meta,$data);
        if (class_exists(BackendSetup::class, false) && BackendSetup::site()) BackendSetup::queue_worker(($result['id'] ?? null) === $meta['id']);
        // Preserve the job ID even when the network result is lost. Never retry blindly.
        wp_safe_redirect(self::url(['job'=>$meta['id'],'notice'=>($result!==null&&($result['id']??null)===$meta['id'])?'received':'unconfirmed']));exit;
    }
    private static function version($v):bool {return is_string($v)&&preg_match('/\A[a-f0-9]{64}\z/D',$v)===1;}
    private static function number($v,int $min,int $max):?int {
        if(!is_string($v)||preg_match('/\A(?:0|[1-9][0-9]{0,6})\z/D',$v)!==1)return null;
        $n=(int)$v;return $n>=$min&&$n<=$max?$n:null;
    }
    public static function review_payload($post):?array {
        if(!is_array($post)||!self::id($post['job']??null)||!self::version($post['version']??null))return null;
        $op=$post['op']??null;
        if(!is_string($op)||!in_array($op,['metadata','rename','split','merge','split_oversized','wording','remove','add'],true))return null;
        $out=['op'=>$op,'version'=>$post['version']];
        if (isset($post['correction_base'])) {
            if (!self::version($post['correction_base'])) return null;
            $out['correction_base']=$post['correction_base'];
        }
        if ($op==='add') {
            $page=self::number($post['source_page']??null,1,1000);
            if ($page===null || !is_string($post['locator']??null)) return null;
            $out['page']=$page;
            $out['locator']=$post['locator'];
        }
        if ($op==='remove' && ($post['confirm_remove']??null)!=='1') return null;
        if($op==='split_oversized')return $out;
        if($op==='metadata'){
            foreach(['title','collection','authority','effective_from','effective_to'] as $k)if(!is_string($post[$k]??null))return null;
            if(strlen($post['title'])>200||$post['title']===''||$post['title']!==trim($post['title'])||preg_match('//u',$post['title'])!==1||preg_match('/[\x00-\x1f\x7f]/',$post['title'])!==0||
                preg_match('/\A[a-z0-9][a-z0-9_-]{0,63}\z/D',$post['collection'])!==1||str_starts_with($post['collection'],'synthetic-')||!in_array($post['authority'],['normative','interpretive'],true))return null;
            foreach(['title','collection','authority'] as $k)$out[$k]=$post[$k];
            foreach(['effective_from','effective_to'] as $k){
                $v=$post[$k];if($v!==''&&preg_match('/\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z/D',$v)!==1)return null;
                $out[$k]=$v===''?null:$v;
            }
        }else{
            $n=$op==='add' && ($post['index']??null)==='-1'?-1:self::number($post['index']??null,0,999);if($n===null)return null;$out['index']=$n;
            if($op==='rename'||$op==='split'){
                $label=$post[$op==='split'?'new_locator':'locator']??null;
                if(!is_string($label)||strlen($label)>96||($label!=='' && preg_match('/\A[A-Za-z0-9][A-Za-z0-9_.-]*(?:\([A-Za-z0-9]+\))*\z/D',$label)!==1))return null;
                $out['locator']=$label;
            }
            if($op==='split'){
                $n=self::number($post['after']??null,0,1000000);if($n===null)return null;$out['after']=$n;
            }
        }
        return $out;
    }
    public static function save_review():void {
        if(!self::allowed()||wp_unslash($_SERVER['REQUEST_METHOD']??null)!=='POST')wp_die('Access denied.','',['response'=>403]);
        $post=wp_unslash($_POST);$job=$post['job']??null;
        if(!self::id($job))wp_die('Invalid draft.','',['response'=>400]);
        check_admin_referer(self::REVIEW.'_'.$job);
        $page=self::number($post['physical_page']??null,1,1000)??1;
        $post['collection']=library_id(scope_policy());
        $body=self::review_payload($post);
        $data=null;
        if (in_array($body['op']??null,['wording','add'],true)) {
            $words=$post[$body['op']==='wording'?'texts':'text']??null;
            if ($body['op']==='wording' ? (!is_array($words) || !array_is_list($words) ||
                array_filter($words,static fn($piece)=>!is_string($piece))) : !is_string($words)) $body=null;
            else {
                $data=wp_json_encode($words,JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
                if (!is_string($data) || strlen($data)>self::LIMIT) $body=null;
            }
        }
        $result=$body===null?['review_error'=>'invalid_review']:self::call('POST','/'.$job.'/review',$body,$data);
        $notice=($result['saved']??false)===true&&($result['state']??null)==='draft'?'review_saved':
            match($result['review_error']??null){'stale_review'=>'review_stale','linked_passage'=>'linked_passage','correction_storage'=>'correction_storage',
                'invalid_review'=>'review_invalid','split_required'=>'split_required',default=>'review_unconfirmed'};
        $focus=self::number($post['index']??null,0,999);
        $location=self::url(['job'=>$job,'physical_page'=>$page,'view'=>self::view($post['view']??null),
                             'review_passage'=>$focus,'notice'=>$notice,'correct_document'=>isset($post['correction_base'])?'1':false,
                             'find_passage'=>is_string($post['find_passage']??null)?$post['find_passage']:'']);
        wp_safe_redirect($location.($focus===null?'':'#tcrc-review-passage-'.$focus));exit;
    }
    public static function delete_draft():void {
        if(!self::allowed()||wp_unslash($_SERVER['REQUEST_METHOD']??null)!=='POST')wp_die('Access denied.','',['response'=>403]);
        $post=wp_unslash($_POST);$job=$post['job']??null;
        if(!self::id($job))wp_die('Invalid draft.','',['response'=>400]);
        check_admin_referer(self::DELETE_DRAFT.'_'.$job);
        if (($post['published_delete']??null)==='1') {
            $collection=library_id(scope_policy());
            $snapshot=$post['snapshot']??null;
            if ($collection===null || !self::can_publish($collection) || ($post['confirm_delete']??null)!=='1' ||
                ($snapshot!==null && !self::version($snapshot))) wp_die('Confirm deletion of the published document.','',['response'=>400]);
            try {
                BackendSetup::remove_published_document($job,$collection,$snapshot);
            } catch (\Throwable $error) {
                $message=$error instanceof RemovalNotice || $error instanceof MigrationNotice ?
                    $error->getMessage() : 'Deletion could not be completed. Check private storage and retry.';
                wp_die('<p>'.esc_html($message).'</p><p><a href="'.
                    esc_url(self::url(['job'=>$job,'delete_draft'=>'1'])).'">Return to document deletion</a></p>',
                    'Document deletion',['response'=>409]);
            }
            wp_safe_redirect(self::url(['notice'=>'document_deleted']));exit;
        }
        $version=$post['version']??null;
        if(!self::version($version)||($post['confirm_delete']??null)!=='1')wp_die('Confirm deletion of this draft.','',['response'=>400]);
        $result=self::call('POST','/'.$job.'/delete-draft',['version'=>$version,'confirm'=>true]);
        if(($result['deleted']??null)===true&&($result['id']??null)===$job){
            wp_safe_redirect(self::url(['notice'=>'draft_deleted']));exit;
        }
        $notice=match($result['delete_error']??null){
            'stale_review'=>'delete_stale',
            'deletion_refused'=>'delete_refused',
            default=>'delete_unconfirmed',
        };
        wp_safe_redirect(self::url(['job'=>$job,'notice'=>$notice]));exit;
    }
    public static function correction(): void {
        $post=wp_unslash($_POST);
        $job=$post['job']??null;
        if (wp_unslash($_SERVER['REQUEST_METHOD']??null)!=='POST' || !self::id($job) ||
            !self::can_publish(library_id(scope_policy())??''))
            wp_die('Correction access denied.','',['response'=>403]);
        check_admin_referer(self::CORRECTION.'_'.$job);
        $cancel=($post['cancel']??null)==='1';
        $snapshot=$post['snapshot']??null;
        if (!self::version($snapshot)) wp_die('Reopen the current document.','',['response'=>400]);
        $result=self::call('POST','/'.$job.'/correction',['snapshot'=>$snapshot,
            'version'=>$post['version']??null,'cancel'=>$cancel,'restart'=>($post['restart']??null)==='1']);
        $editing=($result['editing']??false)===true;
        $notice=array_key_exists('editing',$result??[])?($cancel?'correction_cancelled':''):
            ($result['review_error']??'correction_unavailable');
        wp_safe_redirect(self::url(['job'=>$job,'view'=>'passages','correct_document'=>$editing?'1':false,
            'physical_page'=>self::number($post['physical_page']??null,1,1000)??1,
            'review_passage'=>self::number($post['review_passage']??null,0,999),'notice'=>$notice]));exit;
    }

    public static function download_original():void {
        if(!self::allowed()||wp_unslash($_SERVER['REQUEST_METHOD']??null)!=='GET')wp_die('Access denied.','',['response'=>403]);
        $job=wp_unslash($_GET['job']??null);if(!self::id($job))wp_die('Invalid draft.','',['response'=>400]);
        check_admin_referer(self::ORIGINAL.'_'.$job);
        $info=self::call('GET','/'.$job);$kind=$info['kind']??null;
        if(($info['state']??null)!=='draft'||!in_array($kind,['.pdf','.txt','.md'],true))wp_die('Original unavailable.','',['response'=>404]);
        $r=DocumentProcess::invoke('GET','/'.$job.'/original',null);
        if($r===null||!self::allowed()||$r['code']!==200)wp_die('Original unavailable.','',['response'=>503]);
        $data=$r['original']??null;$hash=$r['data']['sha256']??null;
        if(!is_string($data)||strlen($data)<1||strlen($data)>self::ORIGINAL_LIMIT||!self::version($hash)||!hash_equals($hash,hash('sha256',$data)))wp_die('Original unavailable.','',['response'=>503]);
        self::send_original($data,$job,$kind,wp_unslash($_GET['inline']??null)==='1');
    }

    private static function send_original(string $data, string $identity, string $kind, bool $inline): void {
        $inline=$inline && $kind==='.pdf' && str_starts_with($data,'%PDF-');
        nocache_headers();
        header('Cache-Control: private, no-store, max-age=0',true);
        header('X-Content-Type-Options: nosniff');
        header('X-Frame-Options: SAMEORIGIN');
        header("Content-Security-Policy: frame-ancestors 'self'");
        header('Content-Type: '.($inline?'application/pdf':'application/octet-stream'));
        header('Content-Disposition: '.($inline?'inline':'attachment').'; filename="document-'.$identity.$kind.'"');
        header('Content-Length: '.strlen($data));
        echo $data;
        exit;
    }
    private static function form_fields(string $job,int $page,string $version,string $view):void {?>
        <input type="hidden" name="view" value="<?php echo esc_attr($view); ?>">
        <input type="hidden" name="action" value="<?php echo esc_attr(self::REVIEW); ?>">
        <input type="hidden" name="job" value="<?php echo esc_attr($job); ?>">
        <input type="hidden" name="physical_page" value="<?php echo esc_attr((string)$page); ?>">
        <input type="hidden" name="version" value="<?php echo esc_attr($version); ?>">
        <?php wp_nonce_field(self::REVIEW.'_'.$job);
        self::document_fields(['correction_base'=>self::$editing,'find_passage'=>self::query('find_passage')]); ?>
    <?php }

    private static function render_passage_blockers(string $job,int $page,array $v,string $view):void {
        $version=$v['version'];$target=SetupWizard::post_url('documents');
        ?>

        <h4>Required · Split long passages</h4>
        <p>The passages listed here are too long to publish. Split them into smaller passages.</p>
        <ul><?php foreach($v['oversized_ranges']??[] as $r):
            if(!is_array($r)||!is_int($r['first_page']??null)||!is_int($r['last_page']??null))continue; ?>
            <li><?php echo esc_html($r['locator']??'Passage'); ?> · <a href="<?php echo esc_url(self::review_link($job,$r['first_page'],'passages',$r['index'])); ?>"><?php
                echo esc_html('Pages '.$r['first_page'].'–'.$r['last_page']); ?></a></li>
        <?php endforeach; ?></ul>
        <?php if($v['oversized']>count($v['oversized_ranges']??[])):?><p>Additional oversized ranges are not listed here.</p><?php endif; ?>
        <?php if(is_int($v['splittable_oversized']??null)&&$v['splittable_oversized']>0):?>
        <form method="post" action="<?php echo esc_url($target); ?>"><?php self::form_fields($job,$page,$version,$view); ?>
        <p><button class="button button-primary" name="op" value="split_oversized">Split long passages automatically</button></p>
        <p>Splits eligible passages at page or line boundaries. Check the result before publishing.</p></form><?php endif; ?>
        <?php
    }

    private static function view($value): string {
        return in_array($value,['text','passages'],true)?$value:'pdf';
    }

    private static function content(string $job, ?string $snapshot, int $page, string $mode, ?int $focus=null, string $query=''): ?array {
        $collection=library_id(scope_policy());
        if ($collection===null) return null;
        return self::call('POST','/'.$job.'/document-view',[
            'snapshot'=>$snapshot,'collection'=>$collection,'page'=>$page,
            'mode'=>$mode,'focus'=>$focus,'query'=>$query,
        ]+($snapshot===null && self::$editing!==null?['correction_base'=>self::$editing]:[]));
    }

    private static function reading_context(?string $snapshot): array {
        if ($snapshot!==null) return ['manage_document'=>'1'];
        return self::$editing===null?[]:['correct_document'=>'1'];
    }

    private static function source_location(array $passage, bool $pdf): string {
        [$first,$last]=$pdf?$passage['pages']:$passage['lines'];
        return ($pdf?'PDF ':'').($first===$last?($pdf?'page ':'line ').$first:
                ($pdf?'pages ':'lines ').$first.'–'.$last);
    }

    private static function passage_card(array $passage, bool $pdf, callable $controls, bool $anchored=false, bool $selected=false): void {
        ?>
        <article class="aurora-passage-card<?php if ($selected) echo ' is-selected'; ?>"
            <?php if ($anchored) echo 'id="tcrc-review-passage-'.(int)$passage['index'].'" tabindex="-1"'; ?>>

            <header><strong><?php echo esc_html($passage['label']??('Passage '.($passage['index']+1))); ?></strong>
                <span><?php echo esc_html(self::source_location($passage,$pdf)); ?></span></header>
            <?php if ($selected): ?><p class="aurora-passage-selection"><strong>Selected passage</strong></p><?php endif;
            $controls($passage); ?>
            <?php if ($passage['portion']): ?><p>Portion on this page</p>
            <?php elseif (!$passage['truncated'] && $passage['pages'][0]!==$passage['pages'][1]): ?><p>Complete passage</p><?php endif; ?>
            <div class="aurora-passage-wording"><?php echo esc_html($pdf?preg_replace('/^<!-- Page [0-9]+ -->\R/m','',$passage['text']):$passage['text']); ?></div>
            <?php if ($passage['truncated']): ?><p>Excerpt. The passage continues beyond the wording shown.</p><?php endif; ?>
        </article>
        <?php
    }

    private static function render_source_tree(string $job, int $page, int $offset): void {
        $tree = self::call('GET','/'.$job.'/tree/'.$offset);
        echo '<nav id="document-outline" class="tcrc-document-tree" aria-label="Document outline">';
        echo '<h3>Document outline</h3>';
        if (empty($tree['tree'])) {
            echo '<p>Outline unavailable for this draft. Use Find in document to locate wording.</p></nav>';
            return;
        }
        echo '<div data-document-review-tree="'.esc_url(self::url(['job'=>$job])).'">';
        echo '<textarea hidden>'.esc_textarea(wp_json_encode(['rows'=>$tree['tree'],'offset'=>$offset])).'</textarea>';
        echo '<div data-document-review-links></div></div>';
        if ($offset > 0) echo '<p><a href="'.esc_url(self::url(['job'=>$job,'physical_page'=>$page,'view'=>'passages','review_offset'=>'0']).'#document-outline').'">First sections</a></p>';
        if (is_int($tree['next_offset'] ?? null)) echo '<p><a href="'.esc_url(self::url(['job'=>$job,'physical_page'=>$page,'view'=>'passages','review_offset'=>$tree['next_offset']]).'#document-outline').'">More sections</a></p>';
        echo '</nav>';
    }

    private static function review_link(string $job, int $page, string $view, ?int $passage=null, ?string $snapshot=null, string $query=''): string {
        $args=['job'=>$job,'physical_page'=>$page,'view'=>$view]+self::reading_context($snapshot);
        if ($passage!==null) $args['review_passage']=$passage;
        if ($query!=='') $args['find_passage']=$query;
        $anchor=$view!=='passages'||$passage===null?'document-viewer':'tcrc-review-passage-'.$passage;
        return self::url($args).'#'.$anchor;
    }

    private static function original_url(string $job, bool $inline=false, ?string $snapshot=null): string {
        $args=$snapshot===null?['action'=>self::ORIGINAL,'job'=>$job]:
            ['action'=>self::LIBRARY_ORIGINAL,'snapshot'=>$snapshot,'revision'=>'R-'.$job];
        if ($inline) $args['inline']='1';
        $nonce=$snapshot===null?self::ORIGINAL.'_'.$job:self::LIBRARY_ORIGINAL.'_'.$snapshot.'_R-'.$job;
        return wp_nonce_url(add_query_arg($args,admin_url('admin-post.php')),$nonce.($inline && $snapshot!==null?'_inline':''));
    }

    private static function render_viewer(string $job, int $page, array $v, bool $pdf, string $view, ?string $snapshot=null): void {
        $pages=$v['pages'];
        $focus=self::number(wp_unslash($_GET['review_passage']??null),0,999);
        $ordinal=self::number(wp_unslash($_GET['passage_number']??null),1,1000);
        if ($ordinal!==null) $focus=$ordinal-1;
        $query=self::query('find_passage');
        $base=['job'=>$job]+self::reading_context($snapshot);
        $views=['pdf'=>'Original PDF','text'=>'Extracted text','passages'=>'Passages'];
        if (!$pdf) unset($views['pdf']);
        ?>
        <section id="document-viewer" class="aurora-document-viewer" aria-label="Document viewer">
            <div class="aurora-document-toolbar">
                <nav aria-label="Document view">
                    <?php foreach ($views as $key=>$label): ?>
                        <a class="button" <?php if ($view===$key) echo 'aria-current="true"'; ?>
                           href="<?php echo esc_url(self::review_link($job,$page,$key,$focus,$snapshot,$query)); ?>"><?php echo esc_html($label); ?></a>
                    <?php endforeach; ?>
                </nav>
                <?php if ($pdf && $view!=='passages'): ?>
                <form method="get" action="<?php echo esc_url(admin_url('admin.php').'#document-viewer'); ?>">
                    <?php self::document_fields($base+['view'=>$view]); ?>
                    <?php if ($page>1): ?><a class="button" href="<?php echo esc_url(self::review_link($job,$page-1,$view,null,$snapshot)); ?>" aria-label="Previous page">Previous</a><?php endif; ?>
                    <label for="aurora-review-page">Page</label>
                    <input id="aurora-review-page" name="physical_page" type="number" min="1" max="<?php echo (int)$pages; ?>" value="<?php echo (int)$page; ?>" required>
                    <span>of <?php echo (int)$pages; ?></span><button class="button">Go</button>
                    <?php if ($page<$pages): ?><a class="button" href="<?php echo esc_url(self::review_link($job,$page+1,$view,null,$snapshot)); ?>" aria-label="Next page">Next</a><?php endif; ?>
                </form>
                <?php endif; ?>
                <form method="get" action="<?php echo esc_url(admin_url('admin.php').'#document-viewer'); ?>">
                    <?php self::document_fields($base+['view'=>'passages','physical_page'=>$page]); ?>
                    <label for="aurora-find-passage">Find in document</label>
                    <input id="aurora-find-passage" name="find_passage" value="<?php echo esc_attr($query); ?>" maxlength="160">
                    <button class="button">Find passages</button>
                    <?php if ($query!==''): ?><a href="<?php echo esc_url(self::review_link($job,$page,'passages',null,$snapshot)); ?>">Clear search</a><?php endif; ?>
                </form>
            </div>
            <?php if ($view==='pdf'):
                $original=self::original_url($job,true,$snapshot??self::$editing).'#page='.$page;
                ?>
                <iframe class="aurora-document-pdf" title="<?php echo esc_attr('Original PDF, page '.$page); ?>" src="<?php echo esc_url($original.'&toolbar=0'); ?>"></iframe>
                <p><a href="<?php echo esc_url($original); ?>" target="_blank" rel="noopener">Open PDF at page <?php echo (int)$page; ?> (new tab)</a></p>
            <?php elseif ($view==='text'):
                $data=self::content($job,$snapshot,$page,'text');
                ?>
                <div class="aurora-document-text" tabindex="0" role="region" aria-label="Extracted text">
                    <?php if (!isset($data['text'])): ?><p>Extracted text is unavailable. Refresh to try again.</p>
                    <?php else: ?>
                        <?php if ($data['blank']): ?><p>This page was flagged for review. Compare its current searchable text with the original.</p><?php endif; ?>
                        <pre><?php foreach (explode("\n",$data['text']) as $offset=>$line) {
                            echo '<span>'.esc_html(sprintf('%5d  %s',$data['first_line']+$offset,$line))."</span>\n";
                        } ?></pre>
                        <?php if ($data['truncated']): ?><p>Excerpt. Open the original to read the full page.</p><?php endif; ?>
                    <?php endif; ?>
                </div>
            <?php else:
                $data=self::content($job,$snapshot,$page,'sequence',$focus,$query);
                $selected=$data['selected']??null;
                ?>
                <?php if ($selected===null): ?><p>Passages are unavailable. Refresh to try again.</p>
                <?php else:
                    $ordinal=$selected['index']+1;
                    $total=$data['total_passages'];
                    $source_page=$selected['pages'][0];
                    $edit_page=$page>=$source_page && $page<=$selected['pages'][1]?$page:$source_page;
                    ?>
                    <?php if ($data['corrected']): ?><p>Corrected searchable text <?php settings_help('document-wording','Edit passage wording'); ?></p><?php endif; ?>
                    <nav class="aurora-passage-navigation" aria-label="Passage navigation">
                        <?php if ($ordinal>1): ?><a class="button" href="<?php echo esc_url(self::review_link($job,$page,'passages',$ordinal-2,$snapshot,$query)); ?>">Previous passage</a><?php endif; ?>
                        <?php if ($ordinal<$total): ?><a class="button" href="<?php echo esc_url(self::review_link($job,$page,'passages',$ordinal,$snapshot,$query)); ?>">Next passage</a><?php endif; ?>
                        <strong>Passage <?php echo esc_html($ordinal.' of '.$total); ?></strong>
                        <?php settings_help('document-passages','Passages'); ?>
                        <form method="get" action="<?php echo esc_url(admin_url('admin.php').'#document-viewer'); ?>">
                            <?php self::document_fields($base+['view'=>'passages','physical_page'=>$page,'find_passage'=>$query]); ?>
                            <label>Passage number <input name="passage_number" type="number" min="1" max="<?php echo (int)$total; ?>" value="<?php echo (int)$ordinal; ?>" required></label>
                            <button class="button">Go to passage</button>
                        </form>
                    </nav>
                    <?php if ($query!==''): ?>
                        <p><?php echo esc_html($data['matches'].' matching passages'); ?></p>
                        <div class="aurora-passage-results" aria-label="Matching passages" role="region">
                            <?php foreach ($data['passages'] as $result):
                                self::passage_card($result,$pdf,static function(array $part) use ($job,$snapshot,$query) {
                                    echo '<p><a href="'.esc_url(self::review_link($job,$part['pages'][0],'passages',$part['index'],$snapshot,$query)).
                                         '">'.esc_html('Open passage '.($part['index']+1)).'</a></p>';
                                });
                            endforeach; ?>
                            <?php foreach (['previous'=>'Earlier matches','next'=>'More matches'] as $key=>$label):
                                if (isset($data[$key])): ?>
                                    <a class="button" href="<?php echo esc_url(self::review_link($job,$page,'passages',$data[$key],$snapshot,$query)); ?>"><?php echo esc_html($label); ?></a>
                                <?php endif;
                            endforeach; ?>
                        </div>
                    <?php endif; ?>
                    <div class="aurora-document-text aurora-document-passages" tabindex="0" role="region" aria-label="Passages">
                        <?php self::passage_card($selected,$pdf,static function(array $part) use ($job,$pdf,$snapshot,$source_page,$edit_page,$v,$data) {
                            if ($pdf)
                                echo '<p><a href="'.esc_url(self::review_link($job,$source_page,'pdf',null,$snapshot)).'">Open original at PDF page '.(int)$source_page.'</a></p>';
                            if ($snapshot===null && empty($v['publication_pending'])) self::render_passage_edit($job,$edit_page,$v,$part,$data['following'],$pdf);
                        },true,true); ?>
                    </div>
                <?php endif; ?>
                <?php if ($snapshot===null && empty($v['publication_pending'])):
                    $offset=self::number(wp_unslash($_GET['review_offset']??null),0,999999);
                    if ($offset!==null) self::render_source_tree($job,$page,$offset);
                    else echo '<p><a href="'.esc_url(self::url($base+['physical_page'=>$page,'view'=>'passages','review_offset'=>'0']).'#document-outline').'">Browse document outline</a></p>';
                endif;
            endif; ?>
            <?php if ($pdf && in_array($page,$v['blank_pages']??[],true) && $snapshot===null): ?>
                <div class="aurora-flagged-page">
                    <p>PDF page <?php echo (int)$page; ?> was flagged during extraction.
                    <?php settings_help('document-flagged','Flagged pages'); ?></p>
                    <p><a href="<?php echo esc_url(self::review_link($job,$page,'pdf')); ?>">Inspect original page</a> ·
                       <a href="<?php echo esc_url(self::review_link($job,$page,'text')); ?>">Inspect extracted text</a></p>
                    <p>Adding text on this page can divide a passage that spans it.</p>
                    <?php self::render_add($job,$page,$v,-1,$view,true); ?>
                </div>
            <?php endif; ?>
        </section>
        <?php
    }

    private static function document_fields(array $args): void {
        self::navigation_fields();
        foreach ($args as $name=>$value) {
            if ($value!==null && $value!=='') echo '<input type="hidden" name="'.esc_attr($name).'" value="'.esc_attr((string)$value).'">';
        }
    }

    private static function query(string $field): string {
        $value=wp_unslash($_GET[$field]??'');
        return is_string($value) && strlen($value)<=640 && preg_match_all('/./us',$value)<=160 ? trim(sanitize_text_field($value)) : '';
    }

    private static function document_types(): array {
        return ['normative'=>'Rules, policies or requirements','interpretive'=>'Guidance or explanations'];
    }

    private static function render_details(string $job, int $page, array $v, string $view): void {
        $types = self::document_types();
        ?>
        <h4>Saved document details</h4>
        <dl class="aurora-document-details">
            <dt>Document type</dt><dd><?php echo esc_html($types[$v['authority']]??'Unavailable'); ?></dd>
            <dt>Valid from</dt><dd><?php echo esc_html($v['effective_from']??'No start date'); ?></dd>
            <dt>Valid until</dt><dd><?php echo esc_html($v['effective_to']??'No end date'); ?></dd>
        </dl>
        <?php if ($v['publication_pending']) return; ?>
        <details class="aurora-document-disclosure"><summary><strong>Edit document details</strong></summary>
        <form method="post" action="<?php echo esc_url(SetupWizard::post_url('documents')); ?>">
            <?php self::form_fields($job,$page,$v['version'],$view); ?>
            <p><label for="review-title">Title</label>
                <input id="review-title" name="title" maxlength="200" value="<?php echo esc_attr($v['title']); ?>" required></p>
            <p><?php setting_label('document-authority','Document type','review-authority'); ?>
                <select id="review-authority" name="authority">
                    <?php foreach ($types as $value=>$label): ?>
                    <option value="<?php echo esc_attr($value); ?>" <?php selected($v['authority'],$value); ?>><?php echo esc_html($label); ?></option>
                    <?php endforeach; ?>
                </select></p>
            <p><label for="review-start">Valid from (optional)</label>
                <input id="review-start" name="effective_from" type="date" value="<?php echo esc_attr($v['effective_from']??''); ?>"></p>
            <p><label for="review-end">Valid until (optional)</label>
                <input id="review-end" name="effective_to" type="date" value="<?php echo esc_attr($v['effective_to']??''); ?>"></p>
            <p class="description">These dates are inclusive. Leave a date blank if there is no limit at that end.</p>
            <p><button class="button" name="op" value="metadata">Save document details</button></p>
        </form>
        </details>
        <?php
    }

    private static function render_passage_edit(string $job,int $page,array $v,array $selected,?array $next,bool $pdf): void {
        $target=SetupWizard::post_url('documents');
        $index=$selected['index'];
        $fields=static function() use ($job,$page,$v,$index) {
            self::form_fields($job,$page,$v['version'],'passages');
            echo '<input type="hidden" name="index" value="'.(int)$index.'">';
        };
        ?>
        <div class="aurora-passage-actions" role="group" aria-label="Edit selected passage">
            <?php if (!empty($selected['oversized'])): ?>
                <p>This passage is too large to edit or publish. Split it into smaller passages first.</p>
            <?php else: ?>
            <details><summary>Edit passage wording</summary>
                <?php settings_help('document-wording','Edit passage wording'); ?>
                <form method="post" action="<?php echo esc_url($target); ?>">
                    <?php $fields(); foreach ($selected['segments'] as $segment): ?>
                        <p><label><?php echo esc_html($segment['page']===null?'Searchable wording':'Searchable wording on PDF page '.$segment['page']); ?>
                            <textarea name="texts[]" rows="6" class="large-text code" spellcheck="false"><?php echo esc_textarea($segment['text']); ?></textarea>
                        </label></p>
                    <?php endforeach; ?>
                    <button class="button" name="op" value="wording">Save wording</button>
                </form>
            </details>
            <?php endif; self::render_add($job,$selected['pages'][1],$v,$selected['index'],'passages',$pdf); ?>
            <details><summary>Edit section or paragraph number</summary>
                <?php settings_help('document-number','Section numbers'); ?>
                <form method="post" action="<?php echo esc_url($target); ?>">
                    <?php $fields(); ?>
                    <p><label>Section or paragraph number <input name="locator" maxlength="96" value="<?php echo esc_attr($selected['label']??''); ?>"></label>
                        <button class="button" name="op" value="rename">Save number</button></p>
                </form>
            </details>
            <?php if ($selected['lines'][0]<$selected['lines'][1] || !empty($selected['inline_split'])): ?>
                <details <?php if (!empty($selected['oversized']) || wp_unslash($_GET['edit_passage']??null)==='split') echo 'open'; ?>><summary>Split passage</summary>
                    <?php self::render_split($job,$page,$selected,$target,$fields); ?>
                </details>
            <?php endif; if ($next!==null): ?>
                <details><summary>Merge with next passage</summary>
                    <?php settings_help('document-merge','Merge passages'); ?>
                    <div class="aurora-merge-preview" aria-label="Passages to merge" role="group">
                        <?php foreach (['Selected passage'=>$selected,'Next passage'=>$next] as $label=>$part): ?>
                            <div><strong><?php echo esc_html($label); ?></strong>
                                <?php
                                if (preg_match('/\A.{1,550}/us',$part['text'],$sample) && strlen($sample[0])<strlen($part['text'])) {
                                    $part['text']=$sample[0];
                                    $part['truncated']=true;
                                }
                                self::passage_card($part,$pdf,static function(){});
                                ?>
                            </div>
                        <?php endforeach; ?>
                    </div>
                    <p>The joined passage keeps the selected passage’s number.</p>
                    <form method="post" action="<?php echo esc_url($target); ?>">
                        <?php $fields(); ?>
                        <button class="button" name="op" value="merge">Join these passages</button>
                    </form>
                </details>
            <?php endif; ?>
            <?php if ($v['total_passages']>1): ?>
                <details><summary>Remove passage</summary>
                    <?php settings_help('document-remove','Remove passage'); ?>
                    <p><?php echo esc_html('Remove passage '.($selected['index']+1).' · '.self::source_location($selected,$pdf)); ?> from searchable text. The downloaded original stays intact.</p>
                    <div class="aurora-passage-wording"><?php echo esc_html($selected['text']); ?></div>
                    <form method="post" action="<?php echo esc_url($target); ?>">
                        <?php $fields(); ?>
                        <p><label><input type="checkbox" name="confirm_remove" value="1" required> Remove this passage from searchable text</label></p>
                        <button class="button" name="op" value="remove">Confirm removal</button>
                    </form>
                </details>
            <?php endif; ?>
        </div>
        <?php
    }

    private static function render_add(string $job,int $page,array $v,int $index,string $view,bool $pdf): void {
        ?>
        <details><summary>Add passage</summary>
            <?php settings_help('document-add','Add passage'); ?>
            <form method="post" action="<?php echo esc_url(SetupWizard::post_url('documents')); ?>">
                <?php self::form_fields($job,$page,$v['version'],$view); ?>
                <input type="hidden" name="index" value="<?php echo (int)$index; ?>">
                <input type="hidden" name="source_page" value="<?php echo (int)$page; ?>">
                <p><?php echo esc_html($pdf?'Source location · PDF page '.$page: 'Insert after passage '.($index+1)); ?></p>
                <p><label>Wording transcribed from the original <textarea name="text" required rows="5" class="large-text code"></textarea></label></p>
                <p><label>Printed number (optional) <input name="locator" maxlength="96"></label>
                    <button class="button" name="op" value="add">Save new passage</button></p>
            </form>
        </details>
        <?php
    }

    private static function render_split(string $job,int $page,array $part,string $target,callable $fields): void {
        [$first,$last]=$part['lines'];
        [$first_page,$last_page]=$part['pages'];
        $index=$part['index'];
        ?>
        <?php settings_help('document-split','Split passage'); ?>
        <?php if ($first_page!==$last_page): ?>
            <p>Choose a boundary on PDF page <?php echo (int)$page; ?> of this passage.
                <?php foreach ([-1=>'Previous boundary page',1=>'Next boundary page'] as $step=>$label):
                    $to=$page+$step;
                    if ($to<$first_page || $to>$last_page) continue;
                    $url=self::url(['job'=>$job,'physical_page'=>$to,'view'=>'passages','review_passage'=>$index,'edit_passage'=>'split','find_passage'=>self::query('find_passage')]+self::reading_context(null)); ?>
                    <a href="<?php echo esc_url($url.'#tcrc-review-passage-'.$index); ?>"><?php echo esc_html($label); ?></a>
                <?php endforeach; ?>
            </p>
        <?php endif; ?>
        <?php if (!empty($part['inline_split'])): ?>
            <form method="post" action="<?php echo esc_url($target); ?>">
                <?php $fields(); ?>
                <input type="hidden" name="after" value="0">
                <input type="hidden" name="new_locator" value="">
                <p>Split inside the long source line at the boundary shown. The original wording and location are preserved.</p>
                <pre><?php echo esc_html($part['inline_split'][0].' | '.$part['inline_split'][1]); ?></pre>
                <button class="button" name="op" value="split">Split long line</button>
            </form>
        <?php endif; ?>
        <?php if (!$part['split_lines'] && empty($part['inline_split'])): ?><p>Open a page with lines inside this passage to choose a boundary.</p>
        <?php elseif ($part['split_lines']): ?>
            <form method="post" action="<?php echo esc_url($target); ?>">
                <?php $fields(); ?>
                <fieldset>
                    <legend>Choose the last line of the first passage</legend>
                    <div class="aurora-split-lines" tabindex="0" role="region" aria-label="Split boundaries">
                        <?php foreach ($part['split_lines'] as $offset=>$wording):
                            $line=$part['split_start']+$offset;
                            $wording=trim($wording);
                            if (preg_match('/\A<!-- Page ([0-9]+) -->\z/D',$wording,$marker)) $wording='PDF page '.$marker[1].' begins';
                            ?>
                            <div class="aurora-split-choice">
                                <label><input type="radio" name="after" value="<?php echo (int)$line; ?>" required>
                                    <strong>Line <?php echo (int)$line; ?></strong> <?php echo esc_html($wording===''?'Blank line':$wording); ?></label>
                                <div class="aurora-split-result">
                                    <strong>Split here</strong><br>
                                    First passage ends at line <?php echo (int)$line; ?> (lines <?php echo esc_html($first.'–'.$line); ?>).<br>
                                    New passage starts at line <?php echo (int)($line+1); ?> (lines <?php echo esc_html(($line+1).'–'.$last); ?>).
                                </div>
                            </div>
                        <?php endforeach; ?>
                    </div>
                </fieldset>
                <p><label>Number for the new passage (optional) <input name="new_locator" maxlength="96"></label>
                    <button class="button" name="op" value="split">Confirm split</button></p>
            </form>
        <?php endif; ?>
        <?php
    }

    private static function render_checklist(string $job, int $page, array $v, array $summary, string $notice, bool $pdf, string $view): void {
        ?>
        <aside class="aurora-document-checklist" aria-label="Review checklist">
        <h3>Review checklist</h3>
        <?php if ($v['blank_pages']): ?>
            <h4>Flagged pages</h4>
            <p>Little or no substantive text was extracted. Compare these pages with the original. <?php settings_help('document-flagged','Flagged pages'); ?></p>
            <ul class="aurora-document-page-links">
            <?php foreach ($v['blank_pages'] as $flagged): ?>
                <li><a class="button" aria-label="<?php echo esc_attr('Flagged page '.$flagged); ?>" <?php if ($flagged===$page) echo 'aria-current="page"'; ?>
                    href="<?php echo esc_url(self::review_link($job,$flagged,'pdf')); ?>"><?php echo (int)$flagged; ?></a></li>
            <?php endforeach; ?>
            </ul>
        <?php endif; ?>
        <?php if ($v['oversized']>0 && !$v['publication_pending']) self::render_passage_blockers($job,$page,$v,$view); ?>
        <?php if (!empty($v['label_locations']) || !empty($summary['unmapped_or_conflicting_records']) ||
            !empty($summary['duplicate_locator_labels']) || !empty($summary['duplicate_index_filenames'])): ?>
            <h4>Information · Repeated or unclear numbers</h4>
            <p>Repeated numbers may be intentional. Compare the wording before correcting an occurrence. <?php settings_help('document-number','Section numbers'); ?></p>
            <?php
            $groups=[];
            foreach ($v['label_locations']??[] as $location) $groups[strtolower($location['label'])][]=$location;
            foreach ($groups as $locations): ?>
                <p><strong><?php echo esc_html($locations[0]['label']); ?></strong></p>
                <ul class="aurora-document-label-links">
                    <?php foreach ($locations as $index=>$location): ?>
                        <li><a href="<?php echo esc_url(self::review_link($job,$location['page'],'passages',$location['index'])); ?>">
                            <?php echo esc_html('Occurrence '.($index+1).($pdf?' · page '.$location['page']:'')); ?></a></li>
                    <?php endforeach; ?>
                </ul>
            <?php endforeach;
            if (!empty($v['more_label_locations'])) echo '<p>Use the document outline for further occurrences.</p>';
        endif; ?>
        <?php if (!empty($summary['unassigned_ranges'])): ?><p>Text outside numbered sections is included in the extraction.</p><?php endif; ?>
        <?php if (self::$editing===null) self::render_details($job,$page,$v,$view); ?>
        </aside>
        <?php
    }

    private static function render_delete_draft(string $job, array $v, bool $retry=false): void {
        $published=$retry || !empty($v['published']);
        $eligible=$published ? ($retry || (empty($v['publication_pending']) &&
            self::version($v['active_snapshot']??null) && self::can_publish($v['collection']??''))) :
            (empty($v['publication_pending']) && self::version($v['delete_version']??null));
        ?>
        <h2><?php echo $retry?'Retry document deletion':($published?'Delete published document':'Delete draft'); ?></h2>
        <?php if (!$eligible): ?>
            <p>Deletion is unavailable while this upload is being processed, a publication needs recovery, or you lack permission to manage the publication.</p>
        <?php else: ?>
            <form method="post" action="<?php echo esc_url(SetupWizard::post_url('documents')); ?>">
                <input type="hidden" name="action" value="<?php echo esc_attr(self::DELETE_DRAFT); ?>">
                <input type="hidden" name="job" value="<?php echo esc_attr($job); ?>">
                <?php if ($published): ?>
                    <input type="hidden" name="published_delete" value="1">
                    <?php if (!$retry): ?><input type="hidden" name="snapshot" value="<?php echo esc_attr($v['active_snapshot']); ?>"><?php endif; ?>
                    <?php if ($retry): ?><p>Some steps may already be complete. Retry to finish removing the document and its stored copies.</p>
                    <?php else: ?>
                        <p>Delete <strong><?php echo esc_html($v['title']); ?></strong><?php if (!empty($v['effective_from'])) echo esc_html(' · Valid from '.$v['effective_from']); ?> and permanently remove this edition from the library.</p>
                        <p>Aurora removes the original, extracted passages, affected indexes, older publication snapshots, and any prepared server backup. It erases saved legacy report answers and investigations that cite the deleted document. Earlier source links may become unavailable. Deleting a replacement leaves its earlier wording superseded. Downloaded backups remain under your control.</p>
                        <p>Pause research and finish outstanding work first. If the remaining library needs an index, review and approve its estimate separately.</p>
                    <?php endif; ?>
                <?php else: ?>
                    <input type="hidden" name="version" value="<?php echo esc_attr($v['delete_version']); ?>">
                    <p>Delete <strong><?php echo esc_html($v['title']); ?></strong> and permanently remove its unpublished original and extracted data.</p>
                <?php endif; ?>
                <?php wp_nonce_field(self::DELETE_DRAFT.'_'.$job); ?>
                <p><label><input type="checkbox" name="confirm_delete" value="1" required> I understand this <?php echo $published?'document':'draft'; ?> cannot be recovered.</label></p>
                <p><button type="submit" class="button"><?php echo $retry?'Retry document deletion':($published?'Permanently delete document':'Permanently delete draft'); ?></button></p>
            </form>
        <?php endif; ?>
        <p><a href="<?php echo esc_url(self::url(['job'=>$job])); ?>">Back to document</a></p>
        <?php
    }

    private static function render_review(string $job, int $page, array $v, array $summary, string $notice, bool $pdf, string $view, ?string $snapshot=null): void {
        ?>
        <h2><?php echo self::$editing!==null?'Edit published passages':($snapshot===null?'Review and publish':'Manage published document'); ?></h2>
        <div class="aurora-document-header">
            <div><h3><?php echo esc_html($v['title']); ?></h3>
            <p><?php echo esc_html(($pdf?$v['pages'].' PDF pages · ':'').$v['total_passages'].' passages'); ?></p></div>
            <div><a href="<?php echo esc_url(self::original_url($job,false,$snapshot??self::$editing)); ?>">Download original</a>
            <?php if (self::$editing===null): ?> · <a href="<?php echo esc_url(self::url(['job'=>$job,'delete_draft'=>'1'])); ?>"><?php echo $snapshot===null?'Delete draft':'Delete document'; ?></a><?php endif; ?></div>
        </div>
        <?php if (($snapshot!==null || self::$editing!==null) && self::can_publish(library_id(scope_policy())??'') && isset($v['version'])):
            if (self::$editing!==null) echo '<p>Corrections are unapplied. The published document stays available until you apply them.</p>'; ?>
            <form method="post" action="<?php echo esc_url(SetupWizard::post_url('documents')); ?>">
                <?php self::document_fields(['action'=>self::CORRECTION,'job'=>$job,'snapshot'=>$v['active_snapshot'],
                    'physical_page'=>$page,'review_passage'=>self::number(wp_unslash($_GET['review_passage']??null),0,999),
                    'version'=>$v['version']]); wp_nonce_field(self::CORRECTION.'_'.$job); ?>
                <?php if (self::$editing!==null): ?>
                    <?php if (empty($v['publication_pending'])): ?><button class="button" name="cancel" value="1">Cancel corrections</button><?php endif; ?>
                <?php elseif (!empty($v['stale_correction'])): ?>
                    <p>The library changed. Restarting corrections discards your unapplied changes.</p>
                    <button class="button" name="restart" value="1">Restart corrections</button>
                <?php else: ?><button class="button">Edit passages</button>
                    <?php settings_help('document-published','Published corrections'); ?>
                    <?php if (($v['authority']??null)==='normative' && empty($v['replaced_on'])): ?>
                        <a class="button" href="<?php echo esc_url(self::url(['edition_of'=>'R-'.$job])); ?>">Upload new edition</a>
                    <?php endif; ?>
                <?php endif; ?>
            </form>
        <?php endif; ?>
        <div class="aurora-document-review">
            <?php self::render_viewer($job,$page,$v,$pdf,$view,$snapshot); ?>
            <?php if ($snapshot===null): self::render_checklist($job,$page,$v,$summary,$notice,$pdf,$view);
            else: ?>
                <aside class="aurora-document-checklist" aria-label="Publication details">
                    <h3>Published <?php settings_help('document-published','Published documents'); ?></h3>
                    <p>Edit passages to correct the searchable extraction. Upload a new edition for a different source.</p>
                    <?php if (!empty($v['replaced_on'])): ?><p>Edition replaced on <?php echo esc_html($v['replaced_on']); ?></p><?php endif; ?>
                    <p><?php echo esc_html(self::document_types()[$v['authority']]??''); ?></p>
                    <p>Valid from <?php echo esc_html($v['effective_from']??'any date'); ?><br>
                        Valid until <?php echo esc_html($v['effective_to']??'no end date'); ?></p>
                    <p><a href="<?php echo esc_url(self::url(self::index_location())); ?>">View library indexing status</a></p>

                </aside>
            <?php endif; ?>
        </div>
        <?php
        if (!empty($v['publication_pending'])) echo '<p>Publication recovery is pending. Retry with the same details before making changes.</p>';
        if (self::$editing!==null) {
            if (!$v['oversized']) {
                $config=research_date_config();
                if (is_array($config)) self::publication_form($job,$page,['published'=>false]+$v,$config,[]);
            }
        } else self::render_publication($job,$page,['published'=>$snapshot!==null]+$v);
    }

    private static function replacement_picker(string $job,int $page,array $v,array $config): array {
        $snapshot=$v['active_snapshot'];
        $published=$v['published']?$snapshot:null;
        $date=$v['effective_from']??null;
        $earlier=[];
        foreach ($v['scope_documents']??[] as $doc) {
            if ($doc['authority']==='normative' && self::edition_revision($doc['revision']) && $doc['revision']!=='R-'.$job &&
                ($date===null || ($doc['effective_from']??null)===null || $doc['effective_from']<$date))
                $earlier[substr($doc['revision'],2)]=$doc['title'];
        }
        if ($v['authority']!=='normative' || !$earlier || $date===null) {
            if ($v['published'] || ($earlier && $v['authority']==='normative')) {
                $reason=match (true) {
                    $v['authority']!=='normative'=>'Passage replacements apply to documents with governing terms.',
                    $date===null=>$v['published']?'The replacement needs a Valid from date. Set it on a new draft before publishing.':
                        'Set a Valid from date in Edit document details to choose a replacement.',
                    default=>'Publish another document with governing terms and an earlier start date, or no start date, to choose an earlier passage.',
                };
                echo '<p>'.esc_html($reason).'</p>';
            }
            return [];
        }
        $location=['job'=>$job,'physical_page'=>$page,'view'=>'passages']+self::reading_context($published);
        $binding=['replace_passage'=>'1','pick_snapshot'=>$snapshot,'pick_version'=>$v['version']];
        ?>
        <section class="aurora-document-disclosure" id="passage-replacement">
            <h3>Passage replacements <?php settings_help('document-replacements','Passage replacements'); ?></h3>
            <?php if (wp_unslash($_GET['replace_passage']??null)!=='1'): ?>
                <p><a href="<?php echo esc_url(self::url($location+$binding).'#passage-replacement'); ?>">Replace an existing passage</a></p>
            <?php elseif (wp_unslash($_GET['pick_snapshot']??null)!==$snapshot || wp_unslash($_GET['pick_version']??null)!==$v['version']): ?>
                <p>The document or library changed. <a href="<?php echo esc_url(self::url($location+$binding).'#passage-replacement'); ?>">Start the passage selection again</a>.</p>
            <?php else:
                $prior=wp_unslash($_GET['earlier_document']??null);
                if (!self::id($prior) || !isset($earlier[$prior])) $prior=null;
                $args=$location+$binding;
                $form=admin_url('admin.php').'#passage-replacement';
                ?>
                <p>Choose an earlier document and compare the wording. The replacement comes from <strong><?php echo esc_html($v['title']); ?></strong>, the document you opened.</p>
                <form method="get" action="<?php echo esc_url($form); ?>">
                    <?php self::document_fields($args); ?>
                    <label>Earlier document <select name="earlier_document" required>
                        <option value="">Choose a document</option>
                        <?php foreach ($earlier as $id=>$title): ?>
                            <option value="<?php echo esc_attr($id); ?>" <?php selected($id,$prior); ?>><?php echo esc_html($title); ?></option>
                        <?php endforeach; ?>
                    </select></label>
                    <button class="button">Open earlier document</button>
                </form>
                <?php
                if ($prior!==null) {
                    $args['earlier_document']=$prior;
                    foreach (['earlier','replacement'] as $side) {
                        $args[$side.'_pick']=self::number(wp_unslash($_GET[$side.'_pick']??null),0,999);
                        $args[$side.'_page']=self::number(wp_unslash($_GET[$side.'_page']??null),1,1000)??1;
                        $args[$side.'_phrase']=self::query($side.'_phrase');
                        $args[$side.'_starting_at']=self::number(wp_unslash($_GET[$side.'_starting_at']??null),0,999);
                    }
                    $old=self::pick_passage($prior,$snapshot,'earlier',$args);
                    $new=self::pick_passage($job,$published,'replacement',$args);
                }
                ?>
                <p><a href="<?php echo esc_url(self::url($location).'#passage-replacement'); ?>">Cancel passage selection</a></p>
                <?php if ($v['published'] && isset($old,$new)) self::publication_form($job,$page,$v,$config,[$old['id'],$new['id']]); ?>
            <?php endif; ?>
        </section>
        <?php
        return isset($old,$new) ? [$old['id'],$new['id']] : [];
    }

    private static function pick_passage(string $job, ?string $snapshot, string $side, array $args): ?array {
        $page=$args[$side.'_page'];
        $chosen=$args[$side.'_pick'];
        $query=$args[$side.'_phrase'];
        $data=self::content($job,$snapshot,$page,'passages',$args[$side.'_starting_at'],$query);
        $selection=$chosen===null?null:self::content($job,$snapshot,1,'selection',$chosen);
        $selected=$selection['passages'][0]??null;
        $caption=$side==='earlier'?'Earlier passage':'Replacement passage';
        $form=admin_url('admin.php').'#'.$side.'-passage';
        ?>
        <section id="<?php echo esc_attr($side.'-passage'); ?>">
            <h4><?php echo esc_html($caption.($data?' · '.$data['title']:'')); ?></h4>
            <?php if ($data===null): ?>
                <p>This page is unavailable. <a href="<?php echo esc_url(self::url(array_replace($args,[$side.'_page'=>1])).'#'.$side.'-passage'); ?>">Open the first page</a>.</p>
            <?php else: ?>
                <form method="get" action="<?php echo esc_url($form); ?>">
                    <?php self::document_fields(array_diff_key($args,array_flip([$side.'_phrase',$side.'_page',$side.'_starting_at']))); ?>
                    <label><?php echo esc_html('Find '.strtolower($caption)); ?> <input name="<?php echo esc_attr($side.'_phrase'); ?>" maxlength="160" value="<?php echo esc_attr($query); ?>"></label>
                    <?php if ($data['pdf']): ?><label>Page <input type="number" name="<?php echo esc_attr($side.'_page'); ?>" min="1" max="<?php echo (int)$data['pages']; ?>" value="<?php echo (int)$page; ?>"></label><?php endif; ?>
                    <button class="button">Browse passages</button>
                </form>
                <?php if ($selected!==null): ?>
                    <details open><summary>Selected <?php echo esc_html(strtolower($caption)); ?></summary>
                        <?php self::passage_card($selected,$data['pdf'],static function(){}); ?>
                        <p><a href="<?php echo esc_url(self::url(array_diff_key($args,[$side.'_pick'=>true])).'#'.$side.'-passage'); ?>">Clear <?php echo esc_html(strtolower($caption)); ?> selection</a></p>
                    </details>
                <?php endif; ?>
                <details <?php if ($selected===null) echo 'open'; ?>><summary><?php echo $selected===null?'Choose a passage':'Choose a different passage'; ?></summary>
                    <div class="aurora-passage-picker" tabindex="0" role="region" aria-label="<?php echo esc_attr($caption.' choices'); ?>">
                        <?php if (!$data['passages']) echo '<p>No passages found. Try a different page or phrase.</p>';
                        foreach ($data['passages'] as $part) {
                            self::passage_card($part,$data['pdf'],static function(array $entry) use ($args,$side) {
                                $url=self::url(array_replace($args,[$side.'_pick'=>$entry['index']]));
                                echo '<p><a class="button" href="'.esc_url($url.'#'.$side.'-passage').'">Select this passage</a></p>';
                            });
                        }
                        foreach (['previous'=>'Earlier results','next'=>'More results'] as $key=>$label) {
                            if (!isset($data[$key])) continue;
                            $url=self::url(array_replace($args,[$side.'_starting_at'=>$data[$key]]));
                            echo '<a class="button" href="'.esc_url($url.'#'.$side.'-passage').'">'.esc_html($label).'</a> ';
                        } ?>
                    </div>
                </details>
            <?php endif; ?>
        </section>
        <?php
        return $selected && !$selected['truncated'] && !$selected['oversized'] ? $selected : null;
    }

    private static function render_publication(string $job,int $page,array $v):void {
        if (!empty($v['relationships'])): ?>
            <section class="aurora-document-disclosure" aria-label="Existing passage replacements">
            <h3>Existing passage replacements</h3>
            <ul><?php foreach ($v['relationships'] as $relationship): ?>
                <li><?php
                    $labels=[];
                    foreach ($relationship['passages'] as $passage) {
                        $labels[]=$passage['title'].' · '.($passage['label']??'Passage').' · '.self::source_location($passage,$passage['pdf']);
                    }
                    echo esc_html(implode(' → ',$labels).' · Effective '.$relationship['date']); ?></li>
            <?php endforeach; ?></ul>
            <p>Published relationships are retained. You can clear a passage selection before confirming it.</p>
            </section>
        <?php endif;

        if (!self::can_publish($v['collection']??library_id(scope_policy())??'')) {
            if ($v['published']) echo '<p>Passage replacements require permission to publish to this library.</p>';
            return;
        }
        $config=research_date_config();
        if (!is_array($config) || !array_key_exists('active_snapshot',$v) || !is_array($v['scope_documents']??null)) {
            echo '<p>Publication controls are unavailable. Check the installed backend and research date settings.</p>';
            return;
        }
        $pair=(!empty($v['edition_of']) && !$v['published']) ? [] : self::replacement_picker($job,$page,$v,$config);
        if (!$v['published'] && !$v['oversized']) self::publication_form($job,$page,$v,$config,$pair);
    }

    private static function publication_form(string $job,int $page,array $v,array $config,array $pair):void {
        $version=$v['version'];$target=SetupWizard::post_url('documents');
        ?>
        <div class="aurora-document-publish">
        <form method="post" action="<?php echo esc_url($target); ?>">
        <input type="hidden" name="action" value="<?php echo esc_attr(self::PUBLISH); ?>">
        <?php foreach(['job'=>$job,'version'=>$version,'collection'=>$v['collection'],'physical_page'=>$page] as $k=>$value):?>
        <input type="hidden" name="<?php echo esc_attr($k); ?>" value="<?php echo esc_attr((string)$value); ?>"><?php endforeach; ?>
        <?php wp_nonce_field(self::PUBLISH.'_'.$job); ?>
        <?php if ($v['published']): ?><input type="hidden" name="manage_document" value="1"><?php endif; ?>
        <?php if (self::$editing!==null): ?><input type="hidden" name="correct_document" value="1"><?php endif; ?>
        <input type="hidden" name="scope_context_revision" value="<?php echo esc_attr(ResearchDate::revision($config)); ?>">
        <input type="hidden" name="active_snapshot" value="<?php echo esc_attr($v['active_snapshot']??''); ?>">
        <?php if (self::$editing===null && is_array($v['edition_of']??null) && empty($v['published'])): $edition=$v['edition_of']; ?>
        <p>Replaces the whole document <?php echo esc_html($edition['title']); ?>. Earlier citations retain their original edition.</p>
        <input type="hidden" name="edition_of" value="<?php echo esc_attr($edition['revision']); ?>">
        <p><label>Replacement valid from <input required type="date" name="edition_date" value="<?php echo esc_attr($v['effective_from']??''); ?>"></label></p>
        <p><label><input type="checkbox" name="confirm_same_date" value="1"> Confirm this is a correction that takes effect on the same date as the earlier edition</label></p>
        <?php elseif ($pair): ?>
            <input type="hidden" name="predecessor" value="<?php echo esc_attr($pair[0]); ?>">
            <input type="hidden" name="successor" value="<?php echo esc_attr($pair[1]); ?>">
            <input type="hidden" name="replacement_date" value="<?php echo esc_attr($v['effective_from']); ?>">
            <p><label><input type="checkbox" name="confirm_replacement" value="1" required>
                Confirm the selected passage replaces the earlier passage from <?php echo esc_html($v['effective_from']); ?></label></p>
        <?php endif; ?>
        <?php if (!$v['published']): ?>
            <p><label><input type="checkbox" name="reviewed" value="1" required> I have reviewed this draft, including any flagged pages, and confirm that no further corrections are required.</label>
                <?php settings_help('document-final-review','Final review'); ?></p>
        <?php endif; ?>
        <?php if (!$v['published'] && self::$editing===null): ?><p>Publishing makes this document and its original available to people who have access to your library. Build the library index to include it in research.</p><?php endif; ?>
        <p><button type="submit" class="button button-primary" name="confirm" value="1"><?php echo self::$editing!==null?'Apply corrections':($v['published']?'Confirm passage replacement':($pair?'Publish with passage replacement':'Publish document')); ?></button></p>
        </form></div>
        <?php
    }

    public static function build_embedding_index(): void {
        if (!BackendSetup::site() || !self::allowed() || wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')
            wp_die('Access denied.', '', ['response'=>403]);
        check_admin_referer(self::EMBEDDING_INDEX);
        $review = wp_unslash($_POST['review'] ?? null);
        $model = wp_unslash($_POST['embedding_model'] ?? null);
        if (!self::version($review) || !is_string($model) || $model !== self::index_model())
            wp_die('Invalid build review.', '', ['response'=>400]);
        if (wp_unslash($_POST['confirm_paid'] ?? null) !== '1')
            wp_die('Confirm the OpenAI embedding charges before building.', '', ['response'=>400]);

        $target = BackendSetup::migration_target();
        $lock = $target === null ? false : BackendSetup::migration_release_lock($target);
        $result = null;
        if (is_resource($lock)) {
            try {
                if (BackendSetup::migration_target() === $target && self::allowed()) {
                    $actor = get_current_user_id();
                    $collections = PublishedResearch::collections(available_collections(facts()));
                    $result = DocumentProcess::invoke('POST', '/embedding-indexes', [
                        'review'=>$review, 'model'=>$model, 'actor'=>$actor,
                        'project'=>ManagedProviderAdmin::project(),
                        'confirm_paid'=>true, 'collections'=>array_column($collections, 'id'),
                    ], null, $lock);
                }
            } finally {
                fclose($lock);
            }
        }
        $state = $result['data']['state'] ?? null;
        if (in_array($state, ['queued', 'building'], true)) BackendSetup::queue_worker(true);
        $url = self::url(self::index_location(wp_unslash($_POST['job'] ?? null)));
        if (in_array($state, ['unavailable', 'blocked', null], true))
            $url = add_query_arg('index_notice', sanitize_key($result['data']['reason'] ?? 'embedding_index_storage_unavailable'), $url);
        wp_safe_redirect($url, 303);
        exit;
    }

    public static function embedding_index_progress(): void {
        if (!BackendSetup::site() || !self::allowed()) wp_send_json_error(null, 403);
        check_ajax_referer(self::EMBEDDING_INDEX);
        $result = DocumentProcess::invoke('GET', '/embedding-index-progress');
        if (($result['code'] ?? null) !== 200) wp_send_json_error(null, 503);
        wp_send_json_success(['state'=>$result['data']['state'] ?? '', 'message'=>self::index_status_message($result['data'])]);
    }

    private static function index_status_message(array $data): string {
        return match ($data['state'] ?? null) {
            'queued' => 'Indexing is queued.',
            'building' => 'Indexing the published library…',
            'ready' => 'The index is current.',
            'available' => 'Ready to build the library index.',
            'failed', 'unavailable', 'blocked' => ManagedProviderAdmin::message($data['reason'] ?? 'embedding_index_storage_unavailable'),
            default => 'Library index status is temporarily unavailable.',
        };
    }

    private static function index_model(): ?string {
        try { return PublishedResearch::indexed_settings()['model']; }
        catch (\RuntimeException $error) { return null; }
    }

    public static function embedding_status(): array {
        $model=self::index_model();
        if ($model===null || !self::allowed()) return [];
        $result=DocumentProcess::invoke('GET','/embedding-indexes',['model'=>$model,
            'project'=>ManagedProviderAdmin::project()]);
        return ($result['code']??null)===200 ? $result['data'] : [];
    }

    public static function index_location($job=null): array {
        return self::id($job) ? ['job'=>$job,'index'=>'1'] : ['index'=>'1'];
    }

    private static function navigation_fields(): void {
        if (SetupWizard::rendering('documents')) {
            SetupWizard::document_navigation_fields();
        } else echo '<input type="hidden" name="page" value="'.esc_attr(self::SLUG).'">';
    }

    private static function render_index(array $data, ?string $job, bool $guided): void {
        $state=$data['state']??null;
        echo '<h2>Index</h2>';
        if ($state==='ready') {
            echo '<p><strong>'.($job ? 'Document ready for research' : 'Library ready for research').'</strong> · The index is current.</p>';
            $research=ManagedProviderAdmin::setup_status(true);
            if (!empty($research['enabled'])) {
                echo '<p><a class="button button-primary" href="'.esc_url(dashboard_url('ask')).'">Open Research</a></p>';
            } else {
                $label=empty($research['ready']) ? 'Review research settings' : 'Enable research';
                echo '<p>Research is unavailable until its setup and activation requirements are met.</p><p><a class="button button-primary" href="'.
                    esc_url($guided?SetupWizard::url('ready'):dashboard_url('providers')).'">'.esc_html($label).'</a></p>';
            }
            return;
        }
        if (isset($data['passages'],$data['model'])) {
            echo '<p>'.esc_html(number_format_i18n($data['passages'])).' passages in the published library</p>';
        }
        if (isset($data['cost'])) {
            echo '<p>Estimated indexing cost · '.esc_html(UsageAdmin::format_money($data['cost'])).' USD ';
            settings_help('document-index-cost','Estimated indexing cost');
            echo '</p>';
        }
        echo '<p role="status" data-index-status>'.esc_html(self::index_status_message($data)).'</p>';
        if (in_array($state,['queued','building'],true)) {
            BackendSetup::queue_worker();
            echo '<p data-index-progress="'.esc_attr(admin_url('admin-ajax.php')).'" data-nonce="'.
                esc_attr(wp_create_nonce(self::EMBEDDING_INDEX)).'"><progress aria-label="Building the library index"></progress></p>';
            echo '<p><a href="'.esc_url(self::url(self::index_location($job))).'">Refresh index status</a></p>';
            if ($state==='queued') BackendSetup::render_worker(self::index_location($job));
        }
        $notice = wp_unslash($_GET['index_notice'] ?? null) ?? ($data['last_failure'] ?? '');
        if (is_string($notice) && $notice !== '' && $notice !== ($data['reason'] ?? ''))
            echo '<p role="alert">'.esc_html(ManagedProviderAdmin::message(sanitize_key($notice))).'</p>';
        if (!empty($data['accounting_reason'])) {
            $message=$data['accounting_reason']==='accounting_fault' ?
                'Accounting is stopped by a fault. Review the existing ledger before resuming provider work.' :
                'Accounting has outstanding work. Check the ledger before starting provider work.';
            echo '<p role="status">'.esc_html($message).'</p>';
        }
        if (($data['earlier_index']??null)==='unreadable')
            echo '<p role="status">The index for an earlier publication could not be verified.</p>';
        elseif (($data['earlier_index']??null)==='ready')
            echo '<p>An index for an earlier publication was verified.</p>';
        if (in_array($data['reason'] ?? '', ['funding_openai_not_authorized','funding_openai_project_changed',
            'migration_allocation_project_changed','migration_allocation_anthropic_only','global_limit','dollar_limit','token_limit'], true))
            echo '<p><a href="'.esc_url(dashboard_url('limits').'#provider-funding').'">Review funding and budget</a></p>';
        if ($state==='available' && isset($data['review'],$data['model'])) {
            echo '<p>Pause research and let outstanding work finish before building.</p>';
            echo '<form method="post" action="'.esc_url(SetupWizard::post_url('documents')).'">';
            wp_nonce_field(self::EMBEDDING_INDEX);
            foreach (['action'=>self::EMBEDDING_INDEX,'job'=>$job??'','embedding_model'=>$data['model'],'review'=>$data['review']] as $name=>$value)
                echo '<input type="hidden" name="'.esc_attr($name).'" value="'.esc_attr($value).'">';
            echo '<p>'.(($data['inputs']??1)===0
                ? 'This build can reuse earlier work without sending excerpts to OpenAI.'
                : 'Approve this estimate from the shared budget. OpenAI receives the published excerpts needed to update the index.').'</p>';
            echo '<p><button type="submit" class="button button-primary" name="confirm_paid" value="1">Approve and build index</button> ';
            echo '<a class="button" href="'.esc_url(self::url()).'">Index later</a></p></form>';
        } elseif ($job && !in_array($state,['queued','building'],true)) {
            echo '<p><a class="button" href="'.esc_url(self::url()).'">Index later</a></p>';
        }
    }

    public static function library_page(int $page): ?array {
        $id=library_id(scope_policy());
        if ($id===null || BackendSetup::config() === null || authorize('standard')!==true) return null;
        $reply=DocumentProcess::invoke('POST','/library',['collection'=>$id,'page'=>$page]);
        return ($reply['code']??null)===200 && $id===library_id(scope_policy()) && authorize('standard')===true
            ? $reply['data'] : null;
    }
    private static function pagination(array $data,int $page,string $key,string $label,array $other): void {
        $size=$data['page_size']??0;
        if ($size<1 || ($data['total']??0)<=$size) return;
        $pages=(int)ceil($data['total']/$size);
        echo '<nav aria-label="'.esc_attr($label).'"><p>';
        if ($page>1) echo '<a class="button" href="'.esc_url(self::url([$key=>$page-1]+$other)).'">Previous</a> ';
        echo esc_html($label.' · '.$page.' of '.$pages);
        if ($page<$pages) echo ' <a class="button" href="'.esc_url(self::url([$key=>$page+1]+$other)).'">Next</a>';
        echo '</p></nav>';
    }
    public static function library_original(): void {
        $id=library_id(scope_policy());
        if (wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'GET' || $id===null || !self::allowed() || authorize('standard')!==true)
            wp_die('Access denied.','',['response'=>403]);
        $snapshot=wp_unslash($_GET['snapshot']??null);$revision=wp_unslash($_GET['revision']??null);
        if (!self::version($snapshot) || !self::edition_revision($revision))
            wp_die('Original unavailable.','',['response'=>404]);
        $inline=wp_unslash($_GET['inline']??null)==='1';
        check_admin_referer(self::LIBRARY_ORIGINAL.'_'.$snapshot.'_'.$revision.($inline?'_inline':''));
        $result=DocumentProcess::invoke('POST','/library-original',['collection'=>$id,'snapshot'=>$snapshot,'revision'=>$revision]);
        $kind=$result['data']['extension']??null;
        if (($result['code']??null)!==200 || !in_array($kind,['.pdf','.md','.txt'],true)
            || $id!==library_id(scope_policy()) || authorize('standard')!==true)
            wp_die('Original unavailable.','',['response'=>404]);
        self::send_original($result['original'],$revision,$kind,$inline);
    }

    private static function render_upload(?array $list):void {
        echo '<h2>Upload</h2>';
        if ($list===null || library_id(scope_policy())===null) {
            echo '<p>Private document service unavailable. Upload is disabled.</p>';
            return;
        }
        ?>
        <form method="post" enctype="multipart/form-data" action="<?php echo esc_url(SetupWizard::post_url('documents')); ?>">
        <input type="hidden" name="action" value="<?php echo esc_attr(self::ACTION); ?>">
        <input type="hidden" name="id" value="<?php echo esc_attr(str_replace('-','',wp_generate_uuid4())); ?>">
        <?php wp_nonce_field(self::ACTION); $editions=self::call('GET','/editions')['editions']??[]; ?>
        <table class="form-table" role="presentation"><tr><th><?php setting_label('document-upload-file', 'Document', 'tcrc-document'); ?></th><td><input id="tcrc-document" type="file" name="document" accept=".pdf,.txt,.md" required><p class="description">PDF, TXT or Markdown. Aurora extracts the text and prepares searchable passages. Maximum <?php echo esc_html(size_format(min(self::LIMIT,wp_max_upload_size()))); ?>.</p></td></tr>
        <tr><th><label for="tcrc-title">Title</label></th><td><input class="regular-text" id="tcrc-title" name="title" maxlength="200" required></td></tr>
        <?php if ($editions): ?>
        <tr><th>Document edition</th><td>
        <details><summary>Replace a published edition</summary>
        <p><label for="aurora-edition-of">Published edition to replace</label>
        <select id="aurora-edition-of" name="edition_of"><option value="">New document</option>
        <?php foreach ($editions as $edition):
            if (!self::edition_revision($edition['revision']??null) || ($edition['collections']??[])!==[library_id(scope_policy())]) continue; ?>
        <option value="<?php echo esc_attr($edition['revision']); ?>" <?php selected(wp_unslash($_GET['edition_of']??null),$edition['revision']); ?>><?php echo esc_html($edition['title']); ?></option>
        <?php endforeach; ?></select></p></details>
        </td></tr><?php endif; ?>
        <tr><th>Automatic passage preparation <?php settings_help('document-processing','Automatic passage preparation'); ?></th><td><fieldset><legend class="screen-reader-text">Automatic passage preparation</legend>
        <label><input type="radio" name="processing" value="whole" checked> Start with one passage</label><br>
        <label><input type="radio" name="processing" value="structured"> Suggest boundaries from article and paragraph numbers (PDF only)</label>
        </fieldset></td></tr></table>
        <p><button type="submit" class="button button-primary">Upload document</button></p></form>
        <?php
    }

    private static function draft_status($state):string {
        return match ($state) {
            'queued'=>'Waiting for extraction',
            'processing'=>'Extracting text…',
            'draft'=>'Ready to review',
            'failed'=>'Extraction failed',
            default=>'Status unavailable',
        };
    }

    private static function render_documents(?array $list,int $draft_page,?array $library,int $library_page):void {
        $drafts=array_filter($list['jobs']??[],static fn($row)=>self::id($row['id']??null) && empty($row['published']));
        $published=$library['documents']??[];
        $can_delete=$published && self::can_publish(library_id(scope_policy())??'');
        ?>
        <h2>Documents</h2>
        <?php if ($library===null): ?><p>The published library is unavailable.</p><?php endif; ?>
        <?php if (!$drafts && !$published): ?><p>No documents on these pages.</p>
        <?php else: ?>
        <table class="widefat striped"><thead><tr><th>Document</th><th>Status</th><th>Actions</th></tr></thead><tbody>
            <?php foreach ($drafts as $row): ?>
                <tr><td><a href="<?php echo esc_url(self::url(['job'=>$row['id']])); ?>"><?php echo esc_html($row['title']??'Document unavailable'); ?></a></td>
                    <td><?php echo esc_html(self::draft_status($row['state']??null)); ?></td>
                    <td><?php if (($row['state']??null)==='draft'): ?>
                        <a href="<?php echo esc_url(self::url(['job'=>$row['id'],'delete_draft'=>'1'])); ?>">Delete draft<span class="screen-reader-text"><?php echo esc_html(' '.$row['title']); ?></span></a>
                    <?php endif; ?></td>
                </tr>
            <?php endforeach; foreach ($published as $row):
                $job=self::edition_revision($row['revision'])?substr($row['revision'],2):null;
                $edition=$row['replaced_on']?'Published · Replaced '.$row['replaced_on']:'Published';
                ?>
                <tr><td><?php if ($job!==null): ?>
                        <a href="<?php echo esc_url(self::url(['job'=>$job,'manage_document'=>'1'])); ?>"><?php echo esc_html($row['title']); ?></a>
                    <?php else: ?>
                        <?php echo esc_html($row['title']); ?>
                    <?php endif; ?></td>
                    <td><?php echo esc_html($edition); ?></td>
                    <td><?php if ($job!==null): ?>
                        <?php if ($can_delete): ?>
                        <a href="<?php echo esc_url(self::url(['job'=>$job,'delete_draft'=>'1'])); ?>">Delete document<span class="screen-reader-text"><?php echo esc_html(' '.$row['title']); ?></span></a>
                        <?php endif; ?>
                    <?php else:
                        $args=['action'=>self::LIBRARY_ORIGINAL,'snapshot'=>$row['snapshot'],'revision'=>$row['revision']];
                        $url=wp_nonce_url(add_query_arg($args,admin_url('admin-post.php')),self::LIBRARY_ORIGINAL.'_'.$row['snapshot'].'_'.$row['revision']); ?>
                        <a href="<?php echo esc_url($url); ?>">Download original<span class="screen-reader-text"><?php echo esc_html(' '.$row['title']); ?></span></a>
                    <?php endif; ?></td>
                </tr>
            <?php endforeach; ?>
        </tbody></table>
        <?php endif;
        if ($list!==null) self::pagination($list,$draft_page,'draft_page','Draft and upload pages',['library_page'=>$library_page]);
        if ($library!==null) self::pagination($library,$library_page,'library_page','Published pages',['draft_page'=>$draft_page]);
    }

    private static function render_notice(string $notice):void {
        [$kind,$message]=match ($notice) {
            'document_deleted'=>['success','Published document permanently deleted. Review indexing status for the remaining library.'],
            'correction_applied'=>['success','The document’s searchable content has changed. Update the library index before resuming research.'],
            'correction_no_change'=>['success','The verified searchable content is unchanged.'],
            'correction_cancelled'=>['success','Corrections cancelled.'],
            'correction_busy'=>['warning','The workspace is busy or could not be verified. Finish current work and retry.'],
            'accounting_not_paused'=>['warning','Pause research before applying corrections.'],
            'accounting_fault','accounting_reconciliation_required','accounting_outstanding'
                =>['warning',RemovalNotice::ACCOUNTING_GUIDANCE],
            'research_result_pending'=>['warning','Wait for active or undelivered research to finish.'],
            'document_work_pending'=>['warning','Finish queued or active document and index work before applying corrections.'],
            'publication_capacity'=>['warning','This change would exceed indexing capacity. Split oversized passages, reduce searchable text, or delete unneeded documents before retrying. Your saved review is still available.'],
            'linked_passage'=>['warning','This passage is part of an established replacement or reference. Leave its wording and boundary intact, or review a new source edition.'],
            'retained_review'=>['warning','This edition has no retained editable review. Recover its complete private backup to edit it.'],
            'correction_unavailable'=>['warning','Corrections could not be opened. Refresh the published document.'],
            'correction_storage'=>['warning','Private storage could not save the correction safely.'],
            'draft_deleted'=>['success','Draft deleted.'],
            'delete_stale'=>['warning','The draft changed. Review it again before deleting.'],
            'delete_refused'=>['warning','Only idle, unpublished drafts with no publication references can be deleted.'],
            'delete_unconfirmed'=>['warning','Deletion could not be confirmed. Refresh the draft list before trying again.'],
            'review_saved'=>['success','Draft changes saved.'],
            'review_stale'=>['warning','The draft changed. Review the current version before continuing.'],
            'split_required'=>['warning','Split this passage into smaller passages before editing its wording.'],
            'review_invalid'=>['warning','Edit not accepted. Check the section number, split position or date.'],
            'review_unconfirmed'=>['warning','Edit not confirmed. Check the current draft before repeating.'],
            'published'=>['success','Publication saved.'],
            'publication_invalid'=>['warning','Publication refused. Check the reviewed document and replacement selection.'],
            'publication_unconfirmed'=>['warning','Publication could not be confirmed. Refresh the review before repeating.'],
            'invalid'=>['error','Upload not accepted. Check the title, file type, size and how the document is divided.'],
            'unconfirmed'=>['warning','Upload not confirmed. Refresh the job status before submitting again.'],
            default=>['',''],
        };
        if ($notice==='correction_applied') echo '<p><a class="button" href="'.esc_url(self::url(self::index_location())).'">Update library index</a></p>';
        if ($message!=='') echo '<div class="notice inline notice-'.esc_attr($kind).'"><p>'.esc_html($message).'</p></div>';
    }

    public static function render(bool $guided=false):void {
        if (!manage()) wp_die('Access denied.','',['response'=>403]);
        if (!$guided) {
            echo '<div class="wrap"><h1>Aurora Reference</h1>';
            dashboard_navigation('documents');
        }
        if (!self::allowed()) {
            echo '<p>Complete <a href="'.esc_url(maintenance_url('backend')).'">backend setup</a> to open the document library.</p>';
            if (!$guided) echo '</div>';
            return;
        }
        $requested=wp_unslash($_GET['job']??null);
        $job=self::id($requested)?$requested:null;
        $notice=wp_unslash($_GET['notice']??'');
        $notice=is_string($notice)?$notice:'';
        $page=self::number(wp_unslash($_GET['physical_page']??null),1,9999)??1;
        $selected=$job===null?null:self::call('GET','/'.$job);
        $state=$selected['state']??null;
        $review=$job!==null && $state==='draft' ? self::call('GET','/'.$job.'/review/'.$page) : null;
        $published=!empty($review['published']) && empty($review['publication_pending']);
        $deleting=$job!==null && wp_unslash($_GET['delete_draft']??null)==='1';
        $requested_index=wp_unslash($_GET['index']??null)==='1';
        $index=$job===null && $requested_index;
        $deletion=self::call('GET','/published-deletion')['job']??null;
        if (self::id($deletion)) {
            if ($deleting && $job===$deletion) self::render_delete_draft($job,[],true);
            else echo '<p>Document deletion is incomplete. <a href="'.esc_url(self::url([
                'job'=>$deletion,'delete_draft'=>'1'])).'">Retry document deletion</a>.</p>';
            if (!$guided) echo '</div>';
            return;
        }
        $verified_fallback=null;
        if ($job!==null && !$review && !$requested_index) {
            $verified_fallback=self::content($job,'',$page,'selection');
            $published=is_array($verified_fallback);
        }
        $correcting=!empty($review['published']) && is_string($review['correction_base']??null) &&
            $review['correction_base']===$review['active_snapshot'] && wp_unslash($_GET['correct_document']??null)==='1';
        if ($correcting) self::$editing=$review['correction_base'];
        $management=$published && !$correcting && !$requested_index && ($notice!=='published' || wp_unslash($_GET['manage_document']??null)==='1');
        $pdf=$verified_fallback['pdf']??(($selected['kind']??null)==='.pdf');
        $view=self::view(wp_unslash($_GET['view']??'passages'));
        if (!$pdf && $view==='pdf') $view='passages';
        $step=$published || $index ? 'Index' : ($state==='draft' ? 'Review and publish' : 'Upload');
        $draft_page=self::number(wp_unslash($_GET['draft_page']??null),1,100000)??1;
        $list=$job===null && !$index ? self::call('GET','/drafts/'.$draft_page) : null;
        ?>
        <section class="postbox" aria-label="Document workflow" data-document-workflow><div class="inside">
        <?php if (!$management): ?>
        <p aria-label="Document workflow steps">
            <?php foreach (['Upload','Review and publish','Index'] as $label):
                if ($label!=='Upload') echo ' <span aria-hidden="true">→</span> ';
                if ($label===$step) echo '<strong aria-current="step">'.esc_html($label).'</strong>';
                else echo esc_html($label);
            endforeach; ?>
        </p>
        <?php endif; self::render_notice($notice);
        if ($job!==null || $index)
            echo '<p><a href="'.esc_url(self::url()).'">Back to documents</a></p>';
        if ($deleting) {
            $confirmation=$review??($verified_fallback===null?[]:$verified_fallback+
                ['published'=>true,'active_snapshot'=>$verified_fallback['snapshot'],'collection'=>library_id(scope_policy())]);
            self::render_delete_draft($job,$confirmation);
        } elseif ($correcting) {
            self::render_review($job,$page,$review,[],$notice,$pdf,$view);
        } elseif ($management) {
            $snapshot=$review['active_snapshot']??$verified_fallback['snapshot'];
            $verified=$verified_fallback??self::content($job,$snapshot,$page,'selection');
            if ($verified===null) echo '<p>The published document is unavailable. Refresh or open its first page.</p>';
            else self::render_review($job,$page,array_replace($review??[],array_diff_key($verified,['version'=>true])),[],$notice,$verified['pdf'],(!$verified['pdf'] && $view==='pdf')?'passages':$view,$snapshot);
        } elseif ($published || $index) {
            if ($published) echo '<p><strong>'.esc_html($review['title']).'</strong> · Published</p>';
            $status=self::embedding_status();
            if ($published && isset($status['publication']) && $status['publication']!==$review['active_snapshot'])
                echo '<p>The published library changed. Reload this document to review its current index.</p>';
            else {
                if ($published) echo '<p><a href="'.esc_url(self::url(['job'=>$job,'manage_document'=>'1'])).'">Manage published document</a></p>';
                self::render_index($status,$job,$guided);
            }
        } elseif ($job===null) {
            self::render_upload($list);
        } elseif (($selected['id']??null)!==$job) {
            echo '<p>Upload status unavailable. Refresh before uploading again.</p><p><a href="'.
                esc_url(self::url(['job'=>$job])).'">Refresh status</a></p>';
        } elseif ($state==='draft') {
            if (!self::version($review['version']??null) || ($review['page']??null)!==$page ||
                !is_int($review['total_passages']??null) ||
                !is_int($review['pages']??null) || !is_int($review['oversized']??null) ||
                !is_array($review['blank_pages']??null)) {
                echo '<p>Review controls unavailable. Refresh the draft or return to its first page.</p>';
                echo '<p><a href="'.esc_url(self::url(['job'=>$job])).'">Open first page</a></p>';
            } else {
                self::render_review($job,$page,$review,$selected['summary']??[],$notice,$pdf,$view);
            }
        } else {
            self::render_extraction($job,$selected);
        }
        ?>
        </div></section>
        <?php if ($job===null && !$index):
            $library_page=self::number(wp_unslash($_GET['library_page']??null),1,100000)??1;
            $library=self::library_page($library_page);
            if (!empty($library['total']) && (self::embedding_status()['state']??null)!=='ready')
                echo '<p><a class="button" href="'.esc_url(self::url(self::index_location())).'">Index published library</a></p>';
            self::render_documents($list,$draft_page,$library,$library_page);
        endif;
        if (!$guided) echo '</div>';
    }

    private static function render_extraction(string $job,array $selected):void {
        $state=$selected['state']??null;
        $pending=in_array($state,['queued','processing'],true);
        ?>
        <h2><?php echo esc_html($selected['title']); ?></h2>
        <p role="status" <?php if ($pending) echo 'data-extraction-progress'; ?>><?php echo esc_html(self::draft_status($state)); ?></p>
        <?php if (is_string($selected['message']??null)): ?><p><?php echo esc_html($selected['message']); ?></p><?php endif; ?>
        <?php if ($pending): ?>
        <p><a href="<?php echo esc_url(self::url(['job'=>$job])); ?>">Refresh extraction status</a></p>
        <?php if ($state==='queued') BackendSetup::render_worker(['job'=>$job]); ?>
        <?php endif;
    }
}
add_action('admin_menu',static function(){
    // Register the hidden admin.php screen with a parent WordPress can resolve for its page title.
    if(manage())add_submenu_page('admin.php','Documents','Documents',Policy::MANAGE,DocumentIntakeAdmin::SLUG,[DocumentIntakeAdmin::class,'render']);
});
add_action('admin_post_'.DocumentIntakeAdmin::EMBEDDING_INDEX,[DocumentIntakeAdmin::class,'build_embedding_index']);
add_action('wp_ajax_'.DocumentIntakeAdmin::EMBEDDING_INDEX,[DocumentIntakeAdmin::class,'embedding_index_progress']);
add_action('admin_post_'.DocumentIntakeAdmin::ACTION,[DocumentIntakeAdmin::class,'upload']);

add_action('admin_post_'.DocumentIntakeAdmin::REVIEW,[DocumentIntakeAdmin::class,'save_review']);
add_action('admin_post_'.DocumentIntakeAdmin::ORIGINAL,[DocumentIntakeAdmin::class,'download_original']);

add_action('admin_post_'.DocumentIntakeAdmin::CORRECTION,[DocumentIntakeAdmin::class,'correction']);
add_action('admin_post_'.DocumentIntakeAdmin::DELETE_DRAFT,[DocumentIntakeAdmin::class,'delete_draft']);

add_action('admin_post_'.DocumentIntakeAdmin::PUBLISH,[DocumentIntakeAdmin::class,'publish']);

add_action('admin_post_'.DocumentIntakeAdmin::LIBRARY_ORIGINAL,[DocumentIntakeAdmin::class,'library_original']);
