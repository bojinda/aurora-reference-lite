<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;
require_once __DIR__.'/MigrationWorkflow.php';

final class MigrationAdmin {
    private const ACTION='tcrc_ca_migration';
    private const CLEAN='tcrc_ca_migration_cleanup';
    private const CHUNK=524288;
    private const RETENTION=DAY_IN_SECONDS;
    private const RESULTS=['export'=>'export.json','check'=>'check.json','install'=>'install.json'];

    private static function target(bool $retention_only=false): array {
        $target=BackendSetup::migration_target($retention_only,BackendSetup::restore_id());
        check_migration($target!==null && get_option('tcrc_ca_disposable_qualification',null)===null,
            'Set up the matched backend on the assistant installation first.');
        return $target;
    }

    private static function slot(array $target): string {
        return dirname($target['data']).'/migration-transfer';
    }

    private static function lock(string $slot, bool $exclusive=true) {
        $root=migration_path(dirname($slot));
        $path=$root.'/.migration-transfer.lock';
        check_migration(!is_link($path),'Private transfer lock is invalid.');
        $mask=umask(0077);
        try { $lock=fopen($path,'c+b'); } finally { umask($mask); }
        $handle=is_resource($lock)?fstat($lock):false;
        $entry=lstat($path);
        if (!$handle || !$entry || $entry['mode']!==0100600 || $entry['nlink']!==1 ||
            $entry['ino']!==$handle['ino'] || $entry['dev']!==$handle['dev'] ||
            $entry['uid']!==fileowner($root) || !flock($lock,($exclusive?LOCK_EX:LOCK_SH)|LOCK_NB)) {
            if (is_resource($lock)) fclose($lock);
            return null;
        }
        return $lock;
    }

    private static function read(string $file, int $limit=2000000): ?array {
        if (!is_file($file)) return null;
        $raw=file_get_contents(migration_path($file,true),false,null,0,$limit+1);
        check_migration(is_string($raw) && strlen($raw)<=$limit,'Private transfer state is too large.');
        return json_decode($raw,true,32,JSON_THROW_ON_ERROR);
    }

    private static function write(string $file, array $state): void {
        $temporary=$file.'.new';
        migration_remove_stale($temporary);
        migration_write($temporary,static fn($emit)=>$emit($state));
        check_migration(rename($temporary,$file),'Could not save private transfer progress.');
    }

    private static function save(string $slot,array $state): void {
        self::write($slot.'/state.json',$state);
    }

    private static function id($value): string {
        check_migration(is_string($value) && preg_match('/\A[a-f0-9]{32}\z/D',$value)===1,'Private transfer identity is invalid.');
        return $value;
    }

    private static function read_state(string $slot): ?array {
        clearstatcache(true,$slot);
        if (!file_exists($slot) && !is_link($slot)) return null;
        $entry=lstat($slot);
        check_migration($entry!==false && $entry['mode']===0040700 &&
            $entry['uid']===fileowner(dirname($slot)) && realpath($slot)===$slot,
            'The private transfer directory could not be verified.');
        $path=$slot.'/state.json';
        check_migration(!is_link($path) && (!file_exists($path) || is_file($path)),
            'The private transfer state could not be verified.');
        $state=self::read($path);
        check_migration($state===null || ($state['release']??null)===TCRC_CA_BACKEND_RELEASE,
            'An earlier release owns this private transfer. Use the matched release to finish or clear it.');
        return $state;
    }

    private static function current(string $slot): ?array {
        $state=self::read_state($slot);
        if ($state!==null) {
            check_migration($state['actor']===get_current_user_id() || $state['phase']==='completed',
                'Another administrator has a transfer in progress. Try again when it is finished.');
            check_migration($state['site']===site_url(),
                'The transfer belongs to a different site.');
        }
        return $state;
    }

    private static function upload(string $slot,array $state,array $post): array {
        check_migration($state['direction']==='import' && $state['phase']==='upload','Select an archive before uploading.');
        $size=filter_var($post['size']??null,FILTER_VALIDATE_INT,['options'=>['min_range'=>1]]);
        $offset=filter_var($post['offset']??null,FILTER_VALIDATE_INT,['options'=>['min_range'=>0]]);
        $chunk=$_FILES['chunk']??null;
        check_migration(is_array($chunk),'Choose a valid transfer file.');
        $temp=$chunk['tmp_name']??null;
        check_migration($size!==false && $offset!==false && ($chunk['error']??null)===UPLOAD_ERR_OK &&
            is_string($temp) && is_uploaded_file($temp),'Choose a valid transfer file.');
        $bytes=filesize($temp);
        check_migration($bytes>0 && $bytes<=self::CHUNK && $offset+$bytes<=$size &&
            $size===($state['size']??$size),'Invalid upload size or position.');
        $path=$slot.'/incoming.zip';
        $mask=umask(0077);
        try { $file=fopen($path,'c+b'); } finally { umask($mask); }
        check_migration(is_resource($file),'Cannot open the private transfer file.');
        try {
            migration_path($path,true);
            $info=fstat($file);
            check_migration($info!==false,'Cannot verify the private transfer file.');
            $length=$info['size'];
            $data=file_get_contents($temp,false,null,0,self::CHUNK+1);
            check_migration(is_string($data) && strlen($data)===$bytes,'Could not read the uploaded chunk.');
            $retry=['offset'=>$offset,'sha256'=>hash('sha256',$data)];
            $pending=$state['upload_retry']??null;
            $repeat=$pending!==null && $offset===$pending['offset'];
            check_migration($pending===null || ($repeat && $pending===$retry) ||
                $offset+$bytes<=$pending['offset'],'Select the same ZIP to resume the interrupted chunk.');
            if ($offset<$length) {
                check_migration(fseek($file,$offset)===0,'Cannot seek to the uploaded chunk.');
                $overlap=min($length-$offset,$bytes);
                check_migration(fread($file,$overlap)===substr($data,0,$overlap),
                    'The selected file differs from the unfinished upload. Select the original file or cancel this import.');
                if ($overlap===$bytes) {
                    if ($repeat) {
                        check_migration(fflush($file)&&fsync($file),'The prior chunk could not be confirmed. Resume the transfer.');
                        unset($state['upload_retry']);
                        self::save($slot,$state);
                    }
                    return ['offset'=>$offset+$bytes];
                }
                // An interrupted write may have saved only the start of this chunk.
                $offset+=$overlap;
                $bytes-=$overlap;
                $data=substr($data,$overlap);
            }
            check_migration($offset===$length,'Upload position changed. Select the file again to resume.');
            $space=disk_free_space($slot);
            check_migration($space!==false && $size-$offset<=$space,'Insufficient private workspace space.');
            check_migration(fseek($file,$offset)===0,'Cannot seek to the upload position.');
            // Block validation until this exact chunk is durably written or replayed.
            $state['size']=$size;
            $state['upload_retry']=$retry;
            self::save($slot,$state);
            if (fwrite($file,$data)!==$bytes || !fflush($file) || !fsync($file)) {
                $rolled_back=ftruncate($file,$offset) && fflush($file) && fsync($file)
                    && (fstat($file)['size']??null)===$offset;
                check_migration($rolled_back,'Upload rollback could not be confirmed. Select the same ZIP to revalidate the interrupted chunk or discard this transfer.');
                check_migration(false,'The chunk could not be saved. Resume the transfer.');
            }
            unset($state['upload_retry']);
            self::save($slot,$state);
        } finally { fclose($file); }
        return ['offset'=>$offset+$bytes];
    }

    private static function result(string $slot,string $mode,array $state): ?array {
        if (($state['invalid_result']??null)===$mode) return null;
        $result=self::read($slot.'/'.self::RESULTS[$mode]);
        if ($mode==='export' && isset($result['bytes'])) {
            $path=$slot.'/transfer.zip';
            if (!is_file($path)) return null;
            check_migration(is_int($result['bytes']) && $result['bytes']>0 &&
                filesize(migration_path($path,true))===$result['bytes'],
                'The temporary backup could not be verified. Cancel or retry the transfer.');
        }
        return $result;
    }

    private static function done(string $slot,string $mode,array $state): array {
        $result=self::result($slot,$mode,$state);
        check_migration(($result['error']??null)!=='retired_provider_assignment',
            'The archive assigns a retired answer model. Assign an OpenAI model in the previous matched release and export a new backup.');
        check_migration(is_array($result) && !isset($result['error']),'This step has not completed successfully.');
        return $result;
    }

    private static function launch(array $target,string $slot,array $state,string $mode,$lock,int $deadline): void {
        $file=$slot.'/'.self::RESULTS[$mode];
        if ($mode!=='export' && $state['phase']===$mode) {
            // Refuse to expose a previous result even if its removal fails.
            $state['invalid_result']=$mode;
            self::save($slot,$state);
        }
        migration_remove_stale($file);
        unset($state['invalid_result']);
        $state['phase']=$mode;
        self::save($slot,$state);
        $args=$mode==='install'?[$state['manifest'],$state['destination_ledger'],$state['proof']]:[];
        $stream=DocumentProcess::run([$target['python'],'-I','-S','-B',$target['release'].'/knowledge/backend_python.py','entry','migration_transfer.py',
            'launch',$mode,$slot,$target['release'],...$args], $target['release'],
            min(4,($deadline-hrtime(true))/1_000_000_000),null,[],null,$lock);
        check_migration(is_resource($stream),'The transfer did not confirm launch. Check progress before resuming.');
        try { check_migration(json_decode((string)stream_get_contents($stream,1024),true)===['started'=>true],
            'The transfer did not confirm launch. Check progress before resuming.'); }
        finally { fclose($stream); }
    }

    private static function plan(array $target,string $slot,array $state,int $end,bool $replacing=false,?string $restore=null): array {
        // A pending install still depends on its reviewed validation result.
        $checked=self::done($slot,'check',$state);
        return migration_review($target,$slot.'/received/bundle',$checked['manifest'],
            $checked,static fn()=>self::within_budget($end),$end,$replacing,$restore);
    }

    private static function handed_off(array $target,array $state): bool {
        $manifest=$state['manifest']??null;
        return $state['phase']==='install' && $manifest!==null && (is_file($target['data'].'/manifest.sha256') ||
            is_dir(dirname($target['data']).'/migration-empty-'.$manifest));
    }

    private static function within_budget(int $end): void {
        check_migration(hrtime(true)<$end,'The WordPress import exceeded its request budget. Resume after checking the host limits.');
    }

    private static function pending(array $target,?array $state): bool {
        return $state!==null && (BackendSetup::restore_id()===$state['id'] ||
            (!empty($state['replacement']) && $state['phase']!=='completed') ||
            (self::handed_off($target,$state) &&
                !str_starts_with((string)get_option(SiteMigration::IMPORT,''),$state['manifest'].':')));
    }

    // The transfer lock is already held. A separate setup lock protects the workspace rename.
    private static function discard_candidate(array $target,string $slot,array &$state): void {
        $manifest=$state['manifest']??null;
        if ($manifest===null) return;
        check_migration(is_string($manifest) && preg_match('/\A[a-f0-9]{64}\z/D',$manifest)===1,
            'The saved import cannot be identified.');
        $lock=BackendSetup::migration_release_lock($target);
        check_migration(is_resource($lock),'The workspace is busy. Try again after the current operation finishes.');
        try {
            check_migration(!self::pending($target,$state),'The workspace handoff has started. Resume this import to finish it.');
            $stage=dirname($target['data']).'/migration-stage-'.$manifest;
            clearstatcache(true,$stage);
            if (!file_exists($stage) && !is_link($stage)) return;
            $entry=lstat(migration_path($stage));
            check_migration(!self::handed_off($target,$state) && $entry!==false &&
                $entry['mode']===0040700 && $entry['uid']===fileowner(dirname($slot)),
                'The prepared workspace could not be verified.');
            $directory=[$entry['dev'],$entry['ino']];
            if (isset($state['stage_cleanup'])) {
                check_migration($state['stage_cleanup']===$directory,'The prepared workspace changed during cleanup.');
            } else {
                check_migration(isset($state['proof'],$state['destination_ledger']) &&
                    file_get_contents(migration_path($stage.'/migration-plan',true))===$state['proof']."\n".$state['destination_ledger'] &&
                    file_get_contents(migration_path($stage.'/manifest.sha256',true))===$manifest,
                    'The prepared workspace belongs to another operation. Its files have been retained.');
                // Keep verified removal authority outside the directory being emptied.
                $state['stage_cleanup']=$directory;
                self::save($slot,$state);
            }
            self::discard($stage);
        } finally { fclose($lock); }
    }

    private static function forget_review(string $slot,array &$state,bool $invalidate=false): void {
        $reviewed=isset($state['proof']);
        if (!$reviewed && !$invalidate) return;
        if ($reviewed) {
            // Reject an older open tab even if a later review returns the same summary.
            $state['id']=bin2hex(random_bytes(16));
            unset($state['proof'],$state['manifest'],$state['destination_ledger'],$state['stage_cleanup']);
        }
        if ($state['phase']!=='upload') $state['phase']='check';
        if ($invalidate) $state['invalid_result']='check';
        if ($reviewed) self::schedule_cleanup($state,$state['expires']);
        self::save($slot,$state);
        if ($invalidate) migration_remove_stale($slot.'/check.json');
    }

    private static function status(string $slot,array $state, bool $busy): array {
        $phase=$state['phase'];
        $status=['id'=>$state['id'],'direction'=>$state['direction'],'phase'=>$phase,'busy'=>$busy];
        if (BackendSetup::restore_id()===$state['id']) return array_replace($status,['phase'=>'reset']);
        if (isset($state['stage_cleanup'])) return array_replace($status,['phase'=>'cleanup']);
        if (isset(self::RESULTS[$phase]) && !$busy) {
            $result=self::result($slot,$phase,$state);
            $status['ready']=$result!==null && !isset($result['error']);
            $status['error']=$result['error']??($result===null?'interrupted':null);
            if ($phase==='export' && $status['ready'] && $state['expires']>time()) {
                $status['download']=wp_specialchars_decode(wp_nonce_url(add_query_arg([
                    'action'=>self::ACTION,'operation'=>'download','id'=>$state['id']
                ],admin_url('admin-post.php')),self::ACTION.'-download-'.$state['id']));
            }
        }
        if ($phase==='completed') $status['summary']=$state['summary'];
        return $status;
    }

    public static function with_document_removal(array $target, callable $operation): array {
        $slot=self::slot($target);
        $lock=self::lock($slot);
        check_migration(is_resource($lock),'Wait for the private transfer to finish before deleting.');
        try {
            $state=self::read_state($slot);
            check_migration($state===null || ($state['direction']??null)==='export' ||
                (($state['phase']??null)==='completed' && !self::pending($target,$state)),
                'Finish or cancel the pending restore before deleting a document.');
            $discard=static function() use ($slot) { self::discard($slot,true); };
            return $operation($discard);
        } finally {
            fclose($lock);
        }
    }

    private static function discard(string $slot,bool $transfer=false): void {
        if (!is_dir($slot)) return;
        $slot=migration_path($slot);
        // Revoke the current result before removing any of its files.
        if ($transfer) migration_remove_stale($slot.'/export.json');
        $items=new \RecursiveIteratorIterator(new \RecursiveDirectoryIterator($slot,
            \FilesystemIterator::SKIP_DOTS),\RecursiveIteratorIterator::CHILD_FIRST);
        foreach ($items as $item) {
            $path=$item->getPathname();
            if ($path===$slot.'/state.json' && !$item->isDir()) continue;
            check_migration($item->isDir()&&!$item->isLink()?rmdir($path):unlink($path),'Could not remove private transfer files.');
        }
        // Keep the transfer identity available for cleanup retries until its entries are gone.
        migration_remove_stale($slot.'/state.json');
        self::remove_directory($slot);
    }

    // The caller holds the exclusive transfer lock. rmdir refuses any newly added entry.
    private static function recover_empty_slot(string $slot,?array $cleanup=null): void {
        if (!is_dir($slot)) return;
        check_migration(self::read_state($slot)===null &&
            !BackendSetup::migration_handoff_pending(dirname($slot)),
            'Private transfer recovery requires an empty slot with no pending workspace handoff.');
        $entries=new \FilesystemIterator($slot,\FilesystemIterator::SKIP_DOTS);
        check_migration(!$entries->valid(),'The transfer directory still contains private files. Inspect it before retrying.');
        try {
            self::remove_directory($slot);
        } catch (MigrationNotice $error) {
            if ($cleanup!==null) self::schedule_cleanup($cleanup,time()+600);
            throw $error;
        }
    }

    private static function remove_directory(string $slot): void {
        check_migration(rmdir($slot),'Could not remove the private transfer directory.');
    }

    private static function schedule_cleanup(array $state,int $when): void {
        $args=[$state['release'],$state['id']];
        if (!wp_next_scheduled(self::CLEAN,$args))
            check_migration(wp_schedule_single_event($when,self::CLEAN,$args)===true ||
                wp_next_scheduled(self::CLEAN,$args)!==false,'Could not schedule cleanup for this private transfer.');
    }

    public static function cleanup(string $release,string $id=''): void {
        try {
            migration_private_response(static fn()=>self::cleanup_slot($release,$id));
        } catch (\Throwable $error) {
            error_log('Aurora Reference Lite could not complete private transfer cleanup.');
        }
    }

    private static function cleanup_slot(string $release,string $id): void {
        if ($release!==TCRC_CA_BACKEND_RELEASE) return;
        $data=BackendSetup::migration_cleanup_data();
        if ($data===null) return;
        $target=['data'=>$data];
        $slot=self::slot($target);
        $lock=self::lock($slot);
        if ($lock===null) {
            self::schedule_cleanup(['release'=>$release,'id'=>$id],time()+600);
            return;
        }
        try {
            $state=self::read_state($slot);
            if ($state===null) {
                if (preg_match('/\A[a-f0-9]{32}\z/D',$id)===1)
                    self::recover_empty_slot($slot,['release'=>$release,'id'=>$id]);
                return;
            }
            if ($state['site']!==site_url() || $state['id']!==$id || self::pending($target,$state)) return;
            if ($state['expires']<=time()) {
                try {
                    self::discard_candidate($target,$slot,$state);
                    self::discard($slot,true);
                } catch (\RuntimeException $error) {
                    self::schedule_cleanup($state,time()+600);
                }
            } else self::schedule_cleanup($state,$state['expires']);
        } finally { fclose($lock); }
    }

    private static function start(string $slot,array $target,?array $current,array $post): array {
        $direction=$post['direction']??null;
        check_migration(in_array($direction,['export','import'],true),'Choose Export or Import.');
        if ($current!==null) {
            check_migration($current['id']===($post['id']??null) && !self::pending($target,$current),
                'Reload the current transfer.');
            check_migration($current['phase']==='completed' ||
                ($current['phase']==='export' && isset(self::result($slot,'export',$current)['bytes'])),
                'Finish or cancel the existing transfer first.');
        }
        $state=['id'=>bin2hex(random_bytes(16)),'actor'=>get_current_user_id(),'site'=>site_url(),
            'release'=>basename($target['release']),'direction'=>$direction,
            'phase'=>$direction==='import'?'upload':'capture','expires'=>time()+self::RETENTION];
        if ($current===null) self::recover_empty_slot($slot);
        self::schedule_cleanup($state,$state['expires']);
        if ($current!==null) self::discard($slot,true);
        check_migration(mkdir($slot,0700),'Cannot create the private transfer directory.');
        try {
            self::save($slot,$state);
        } catch (\Throwable $error) {
            self::discard($slot,true);
            throw $error;
        }
        return self::status($slot,$state,false);
    }

    private static function advance(array $target,string $slot,array $state,string $op,array $post,$lock,int $deadline): array {
        $phase=$state['phase'];
        $resetting=BackendSetup::restore_id()===$state['id'];
        check_migration(!$resetting || $op==='approve','Retry the confirmed restore before starting another transfer.');
        if (in_array($op,['prepare','review','approve','resume','finish'],true))
            SiteMigration::bound_database_waits($deadline);
        check_migration(!isset($state['stage_cleanup']) || $op==='cancel','Retry cleanup before continuing.');
        if ($op==='chunk') return self::upload($slot,$state,$post);
        if ($op==='cancel') {
            check_migration($phase!=='completed' && !self::handed_off($target,$state),
                'This transfer has completed or is being installed. Reload to see the available actions.');
            self::discard_candidate($target,$slot,$state);
            self::discard($slot,true);
            return ['phase'=>'idle'];
        }
        if ($op==='prepare') {
            if ($state['direction']==='export') {
                check_migration(in_array($phase,['capture','export'],true),'The export is unavailable.');
                check_migration(!isset(self::result($slot,'export',$state)['bytes']),
                    'Start a new transfer to generate another backup.');
                $path=$slot.'/wordpress.jsonl';
                $fences=BackendSetup::migration_source_locks($target);
                try {
                    $ledger=$target['data'].'/provider/live.sqlite';
                    $before=migration_ledger_digest($ledger,static fn()=>self::within_budget($deadline));
                    migration_snapshot($path,static fn()=>self::within_budget($deadline));
                    $boundary=$path.'.ledger';
                    migration_remove_stale($boundary);
                    $prior=get_option(SiteMigration::SUMMARY,[])['historical_ledger']??null;
                    migration_write($boundary,static fn($emit)=>$emit([$before,$prior]));
                    if ($phase==='export') {
                        // A retry cannot make a revoked URL valid again.
                        $state['id']=bin2hex(random_bytes(16));
                        self::schedule_cleanup($state,$state['expires']);
                    }
                    self::launch($target,$slot,$state,'export',[$lock,...$fences],$deadline);
                } finally {
                    foreach ($fences as $fence) fclose($fence);
                }
            } else {
                check_migration(in_array($phase,['upload','check','install'],true) && !self::handed_off($target,$state),
                    'Resume the pending installation.');
                self::discard_candidate($target,$slot,$state);
                self::forget_review($slot,$state,true);
                check_migration(!isset($state['upload_retry']) && isset($state['size']) && is_file($slot.'/incoming.zip') &&
                    filesize($slot.'/incoming.zip')===$state['size'],'Complete the archive upload first.');
                SiteMigration::check_destination_database();
                self::launch($target,$slot,$state,'check',$lock,$deadline);
            }
        } elseif ($op==='review') {
            check_migration($phase==='check','Validate the selected archive first.');
            try { $plan=self::plan($target,$slot,$state,$deadline,true); }
            catch (\Throwable $error) {
                self::forget_review($slot,$state);
                throw $error;
            }
            if (isset($state['proof']) && $state['proof']!==$plan['proofId']) {
                $state['id']=bin2hex(random_bytes(16));
                self::schedule_cleanup($state,$state['expires']);
            }
            $state['manifest']=$plan['digest'];
            $state['destination_ledger']=$plan['checked']['destination_ledger'];
            $state['proof']=$plan['proofId'];
            self::save($slot,$state);
            return ['id'=>$state['id'],'phase'=>'review','compatibility'=>$plan['summary'],'destination'=>site_url()];
        } elseif ($op==='approve' || $op==='resume') {
            check_migration(isset($state['proof']) && (($op==='approve' && ($phase==='check' || $resetting)) ||
                ($op==='resume' && $phase==='install')),'Review the selected archive before confirming import.');
            if ($op==='approve') {
                check_migration(($post['confirmation']??null)==='replace','Confirm that the backup replaces existing assistant data.');
                $checked=self::done($slot,'check',$state);
                if (!$resetting) {
                    $plan=self::plan($target,$slot,$state,$deadline,true);
                    check_migration($plan['proofId']===$state['proof'],
                        'The destination changed. Review the backup again.');
                }
                $prepared=static function() use ($target,$slot,&$state,$checked,$deadline) {
                    $checked['destination_ledger']=migration_destination_digest($target,$checked['manifest']);
                    self::write($slot.'/check.json',$checked);
                    $plan=self::plan($target,$slot,$state,$deadline,false,$state['id']);
                    $state['destination_ledger']=$checked['destination_ledger'];
                    $state['proof']=$plan['proofId'];
                    $state['phase']='install';
                    $state['replacement']=true;
                    self::save($slot,$state);
                };
                BackendSetup::reset_for_restore($target,$state['id'],$slot.'/received/bundle',
                    $checked['manifest'],$checked['destination_ledger'],$deadline,$prepared);
            }
            self::launch($target,$slot,$state,'install',$lock,$deadline);
        } elseif ($op==='finish') {
            check_migration($phase==='install','Authorize the import first.');
            $summary=SiteMigration::completed($state['proof']);
            if ($summary===null) {
                $installed=self::done($slot,'install',$state);
                try {
                    $plan=self::plan($target,$slot,$state,$deadline);
                    check_migration($state['proof']===$plan['proofId'] && $installed['installed']===$plan['digest'],
                        'The destination changed. Review the current compatibility summary before confirming import.');
                } catch (\Throwable $error) {
                    if (!self::handed_off($target,$state)) {
                        self::discard_candidate($target,$slot,$state);
                        self::forget_review($slot,$state,true);
                    } else {
                        throw new MigrationNotice('The workspace handoff is pending. Restore the reviewed destination settings before resuming.',0,$error);
                    }
                    throw $error;
                }
                $summary=migration_finish($target,$plan,static fn()=>self::within_budget($deadline),$deadline);
            } else {
                $summary=migration_schedule_retention($summary);
            }
            $state['expires']=time()+self::RETENTION;
            self::schedule_cleanup($state,$state['expires']);
            $state['phase']='completed';
            $state['summary']=$summary;
            self::save($slot,$state);
            return self::status($slot,$state,false);
        } else {
            throw new \RuntimeException('Unknown migration action.');
        }
        return ['id'=>$state['id'],'phase'=>'working'];
    }

    private static function download(array $target,string $id): void {
        $slot=self::slot($target);
        $lock=self::lock($slot,false);
        check_migration($lock!==null,'The private archive is being prepared.');
        $file=null;
        try {
            $state=self::current($slot);
            check_migration(($state['id']??null)===$id && $state['phase']==='export' &&
                $state['expires']>time(),'This download is unavailable.');
            $package=self::done($slot,'export',$state);
            $file=fopen(migration_path($slot.'/transfer.zip',true),'rb');
            $size=$package['bytes'];
            check_migration(is_resource($file) && is_int($size) && $size>0 &&
                (fstat($file)['size']??null)===$size,'The private archive could not be opened.');
            $start=0;
            $end=$size-1;
            $range=wp_unslash($_SERVER['HTTP_RANGE']??null);
            if (is_string($range)) {
                if (!preg_match('/\Abytes=([0-9]{1,16})-([0-9]{0,16})\z/D',$range,$match) ||
                    (int)$match[1]>=$size || ($match[2]!=='' && (int)$match[2]<(int)$match[1])) {
                    nocache_headers();
                    header('Cache-Control: private, no-store');
                    header('Accept-Ranges: bytes');
                    status_header(416);
                    header('Content-Range: bytes */'.$size);
                    return;
                }
                $start=(int)$match[1];
                if ($match[2]!=='') $end=min($end,(int)$match[2]);
            }
            check_migration(fseek($file,$start)===0,'The private archive could not be opened.');
            nocache_headers();
            header('Cache-Control: private, no-store');
            header('X-Content-Type-Options: nosniff');
            header('Content-Type: application/zip');
            header('Content-Disposition: attachment; filename="assistant-migration.zip"');
            header('Accept-Ranges: bytes');
            if (is_string($range)) {
                status_header(206);
                header("Content-Range: bytes $start-$end/$size");
            }
            $remaining=$end-$start+1;
            header('Content-Length: '.$remaining);
            try {
                while ($remaining>0 && !connection_aborted()) {
                    $chunk=fread($file,min($remaining,524288));
                    if (!is_string($chunk) || $chunk==='') break;
                    echo $chunk;
                    $remaining-=strlen($chunk);
                }
            } catch (\Throwable $error) {
                // A partial binary response must stay partial.
            }
        } finally {
            if (is_resource($file)) fclose($file);
            fclose($lock);
        }
    }

    public static function handle(): void {
        if (!manage() || !BackendSetup::site()) wp_die('Access denied.','',['response'=>403]);
        if (wp_unslash($_SERVER['REQUEST_METHOD']??'')==='GET' && wp_unslash($_GET['operation']??null)==='download') {
            try {
                $id=self::id(wp_unslash($_GET['id']??null));
            } catch (MigrationNotice $error) {
                wp_die('The private download is unavailable.','',['response'=>404]);
            }
            check_admin_referer(self::ACTION.'-download-'.$id);
            $ignore_abort=ignore_user_abort(true);
            $unavailable=false;
            try {
                migration_private_response(static fn()=>self::download(self::target(true),$id));
            } catch (\Throwable $error) {
                $unavailable=!headers_sent();
            } finally {
                ignore_user_abort((bool)$ignore_abort);
            }
            if ($unavailable) wp_die('The private download is unavailable.','',['response'=>404]);
            exit;
        }
        if (wp_unslash($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('POST required.','',['response'=>405]);
        check_admin_referer(self::ACTION);
        $deadline=hrtime(true)+12_000_000_000;
        $result=null;
        $message=null;
        try {
            $result=migration_private_response(static function() use ($deadline) {
                $lock=null;
                try {
                    $post=wp_unslash($_POST);
                    $op=$post['operation']??'status';
                    $target=self::target(in_array($op,['status','cancel'],true));
                    $slot=self::slot($target);
                    $lock=self::lock($slot);
                    $state=self::current($slot);
                    if ($op==='status') {
                        $result=$state===null?['phase'=>is_dir($slot)?'cleanup':'idle',
                            'busy'=>$lock===null,'summary'=>get_option(SiteMigration::SUMMARY,null)]:
                            self::status($slot,$state,$lock===null)+['can_review'=>!self::handed_off($target,$state),
                                'expired'=>$state['expires']<=time() && !self::pending($target,$state)];
                    } else {
                        check_migration($lock!==null,'A private transfer step is active. Check progress before continuing.');
                        if ($op==='start') {
                            $result=self::start($slot,$target,$state,$post);
                        } elseif ($op==='cancel' && $state===null) {
                            self::recover_empty_slot($slot);
                            $result=['phase'=>'idle'];
                        } else {
                            check_migration($state!==null && $state['id']===self::id($post['id']??null),'Reload the current transfer.');
                            check_migration($state['expires']>time() || self::pending($target,$state) ||
                                in_array($op,['cancel','finish'],true),'This private transfer expired. Discard it and start again.');
                            $result=self::advance($target,$slot,$state,$op,$post,$lock,$deadline);
                        }
                    }
                    return $result;
                } finally {
                    if (is_resource($lock)) fclose($lock);
                }
            });
        } catch (\Throwable $error) {
            $message=$error instanceof MigrationNotice || $error instanceof RemovalNotice
                ? $error->getMessage() : 'The operation failed validation. Check progress before resuming.';
        }
        if ($message!==null) wp_send_json_error(['message'=>$message],409);
        wp_send_json_success($result);
    }

    public static function render(): void {
        if (!manage() || !BackendSetup::site()) return;
        echo '<section class="tcrc-dash-panel"><h2>Backup &amp; migration '; settings_help('site-migration','Backup & migration'); echo '</h2>';
        try { migration_private_response(static fn()=>self::target(true)); } catch (\Throwable $error) {
            $message=$error instanceof MigrationNotice ? $error->getMessage() : 'The private backup controls are unavailable.';
            echo '<p>'.esc_html($message).'</p></section>';
            return;
        }
        ?>
        <div data-migration-admin data-endpoint="<?php echo esc_url(admin_url('admin-post.php')); ?>"
             data-action="<?php echo esc_attr(self::ACTION); ?>" data-nonce="<?php echo esc_attr(wp_create_nonce(self::ACTION)); ?>">
            <div data-migration-start>
                <h3>Export <?php settings_help('assistant-backup-export', 'Export assistant'); ?></h3>
                <p>Download and keep your own backup ZIP in private storage. Starting another valid transfer replaces the temporary result.</p>
                <button type="button" class="button button-primary" data-export disabled>Export assistant</button>
            </div>
            <form data-migration-upload>
                <h3>Restore a Lite backup</h3>
                <p>Use a backup from a trusted compatible Lite installation. Restoring replaces this site’s assistant data. Pause research and finish outstanding work before confirming.</p>
                <label for="tcrc-migration-archive">Select ZIP file</label>
                <?php settings_help('assistant-backup-upload', 'Select ZIP file'); ?>
                <input id="tcrc-migration-archive" type="file" name="archive" accept=".zip,application/zip" required disabled>
            </form>
            <div data-migration-review hidden></div>
            <p role="status" aria-live="polite" data-migration-status>Loading transfer status…</p>
            <div data-migration-actions></div>
            <template data-migration-help><?php settings_help('assistant-backup-progress', 'Transfer review and progress'); ?></template>
        </div></section>
        <?php
    }
}

add_action('admin_post_tcrc_ca_migration',[MigrationAdmin::class,'handle']);
add_action('tcrc_ca_migration_cleanup',[MigrationAdmin::class,'cleanup'],10,2);
