<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;
require_once __DIR__.'/SiteMigration.php';

// Only fixed operator instructions belong in this exception.
final class MigrationNotice extends \RuntimeException {}

function check_migration(bool $ok,string $message): void {
    if (!$ok) throw new MigrationNotice($message);
}

// Keep native transfer diagnostics in the existing PHP log and preserve error handlers.
function migration_private_response(callable $operation) {
    $display=ini_get('display_errors');
    $restore=$display!=='' && $display!=='0' && $display!==false;
    try {
        if ($restore) {
            check_migration(ini_set('display_errors','0')!==false && in_array(ini_get('display_errors'),['','0'],true),
                'The private transfer response could not be protected.');
        }
        return $operation();
    } finally {
        if ($restore && ini_get('display_errors')!==$display) {
            try {
                $restored=ini_set('display_errors',$display)!==false && ini_get('display_errors')===$display;
            } catch (\Throwable $error) {
                $restored=false;
            }
            if (!$restored) error_log('Aurora Reference Lite could not restore PHP diagnostic display after a private transfer.');
        }
    }
}

function migration_path(string $path, bool $file=false): string {
    check_migration(realpath($path)===$path && !(fileperms($path)&0077) &&
        preg_match('~(?:^|/)www(?:/|$)~',$path)!==1 &&
        !str_starts_with($path,rtrim(realpath(ABSPATH),'/').'/') &&
        ($file ? is_file($path) : is_dir($path)), 'Use an owner-private canonical path outside web storage.');
    return $path;
}

function migration_write(string $path,callable $emit): void {
    migration_path(dirname($path));
    $previous=umask(0077);
    try {$file=fopen($path,'xb');} finally {umask($previous);}
    check_migration(is_resource($file),'The output file must be new.');
    try {
        $emit(static function($record) use ($file) {
            $line=json_encode($record,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES)."\n";
            check_migration(fwrite($file,$line)===strlen($line),'Private snapshot write failed.');
        });
        check_migration(fflush($file)&&fsync($file),'Private snapshot write could not be confirmed.');
    } catch (\Throwable $error) {
        if (!unlink($path)) {
            throw new MigrationNotice('Private snapshot cleanup failed. Check private storage before retrying.',0,$error);
        }
        throw $error;
    } finally {
        fclose($file);
    }
}

// Remove only an owned transfer entry while the caller holds the transfer lock.
function migration_remove_stale(string $path): void {
    clearstatcache(true,$path);
    if (file_exists($path) || is_link($path)) {
        check_migration(unlink($path),'Could not remove stale private transfer state. Check private storage before retrying.');
    }
}

function migration_snapshot(string $path, ?callable $checkpoint=null): void {
    migration_remove_stale($path);
    migration_write($path,static function($write)use($checkpoint){
        SiteMigration::snapshot_wordpress(static function($kind,$row)use($write,$checkpoint){
            if ($checkpoint!==null) $checkpoint();
            $write([$kind,$row]);
        });
    });
}

function migration_activate(array $target,array $plan,?int $deadline,$lock): array {
    $command=[$target['python'],'-I','-S','-B',$target['release'].'/knowledge/backend_python.py','entry','migration_bundle.py',
        'activate',$target['data'],$plan['bundle'],$plan['digest'],$plan['checked']['destination_ledger'],$plan['proofId']];
    $stream=DocumentProcess::run($command,$target['release'],
        $deadline===null?300:max(0,($deadline-hrtime(true))/1_000_000_000),null,[],null,$lock);
    check_migration(is_resource($stream),'Backend bundle verification or installation refused. Inspect the workspace before retrying.');
    try {
        $result=json_decode((string)stream_get_contents($stream,8_000_000),true,32,JSON_THROW_ON_ERROR);
        check_migration(is_array($result)&&!isset($result['error']),'Backend bundle operation failed.');
        return $result;
    } finally { fclose($stream); }
}

function migration_destination_digest(array $target,string $digest,?callable $checkpoint=null): string {
    $parked=dirname($target['data']).'/migration-empty-'.$digest;
    $directory=is_dir($parked)?$parked:$target['data'];
    return migration_ledger_digest($directory.'/provider/live.sqlite',$checkpoint);
}

function migration_ledger_digest(string $path,?callable $checkpoint=null): string {
    $file=fopen(migration_path($path,true),'rb');
    check_migration(is_resource($file),'Cannot read the private ledger.');
    $hash=hash_init('sha256');
    try {
        while (!feof($file)) {
            if ($checkpoint!==null) $checkpoint();
            $bytes=fread($file,1024*1024);
            check_migration(is_string($bytes) && ($bytes!=='' || feof($file)),'Cannot read the private ledger.');
            hash_update($hash,$bytes);
        }
        return hash_final($hash);
    } finally { fclose($file); }
}

function migration_review(array $target,string $bundle,string $digest,array $checked,
                          ?callable $checkpoint=null,?int $deadline=null,bool $replacing=false,?string $restore=null): array {
    $actor=get_current_user_id();
    $capabilities=SiteMigration::administrator_capabilities($actor);
    $baseline=$replacing ? migration_ledger_digest($target['data'].'/provider/live.sqlite',$checkpoint)
        : migration_destination_digest($target,$digest,$checkpoint);
    check_migration(hash_equals($checked['destination_ledger'],$baseline),
        'The destination ledger changed. Validate the selected archive again.');
    $wordpress=migration_path($bundle.'/wordpress.jsonl',true);
    $pending=$target['data'].'/manifest.sha256';
    if (!is_dir($target['data'])) {
        $parent=dirname($target['data']);
        check_migration(is_dir($parent.'/migration-empty-'.$digest) &&
            is_file($parent.'/migration-stage-'.$digest.'/manifest.sha256'), 'Destination workspace is missing.');
    }
    if (!$replacing && is_file($pending))
        check_migration(trim((string)file_get_contents($pending))===$digest,'Another import is already staged.');
    if ($replacing) SiteMigration::check_destination_database();
    else SiteMigration::require_empty_wordpress();
    [$profile,$policy,$counts,$authority]=SiteMigration::review_wordpress($wordpress,$checked['wordpress'],$checkpoint);
    $retention=$policy===null?null:['days'=>$policy['days'],'requires_adoption'=>true,'source_adopter'=>$policy['adopted_by']];
    require_once __DIR__.'/SettingsProfile.php';
    $destination_site=get_option('siteurl');
    $read=static fn()=>DocumentProcess::migration_read($target,$bundle.'/documents',$deadline,$restore);
    [$before,$after,$issues]=SettingsProfile::migration_changes($profile,$read,$authority);
    if (!empty($authority['project'])) {
        $before['tcrc_ca_openai_project']=get_option('tcrc_ca_openai_project',null);
        $after['tcrc_ca_openai_project']=$authority['project'];
    }
    $summary=['status'=>'imported','manifest'=>$digest,'source_site'=>$authority['site'],'ledger_sources'=>$authority['ledger_sources']??[],
        'publications'=>$checked['publications'],'indexes'=>$checked['indexes'],'retired_description_files'=>$checked['retired_description_files'],
        'retired_indexes'=>$checked['retired_indexes'],
        'wordpress'=>$counts,'manual'=>$issues,'ledger'=>$checked['ledger'],'retention'=>$retention,
        'historical_ledger'=>$checked['historical_ledger'],'destination_ledger'=>$checked['destination_ledger']];
    if ($checkpoint!==null) $checkpoint();
    $key=hash('sha256',serialize([$actor,$digest,
        $before,$after,$summary,$capabilities,$destination_site]));
    $proofId=$digest.':'.$key;
    return compact('digest','proofId','wordpress','counts','checked','before','after',
        'actor','target','summary','bundle','capabilities','destination_site');
}

function migration_finish(array $target,array $plan,?callable $checkpoint=null,?int $deadline=null): array {
    if ($summary=SiteMigration::completed($plan['proofId'])) return migration_schedule_retention($summary);
    if ($deadline!==null) SiteMigration::bound_database_waits($deadline);
    $lock=BackendSetup::migration_release_lock($target);
    check_migration(is_resource($lock),'The selected release changed or is busy.');
    try {
        check_migration(BackendSetup::migration_target()===$target,'Destination selection changed during the import.');
        SiteMigration::apply_wordpress($plan,static function()use($target,$plan,$deadline,$lock){
            migration_activate($target,$plan,$deadline,$lock);
        },$checkpoint);
    } finally { fclose($lock); }
    return migration_schedule_retention($plan['summary']);
}

function migration_schedule_retention(array $summary): array {
    if ((($summary['retention']??null)!==null || ProblemReports::configured_days()!==null) && !wp_next_scheduled(ProblemReports::PURGE))
        check_migration(wp_schedule_event(time()+3600,'hourly',ProblemReports::PURGE)===true ||
            wp_next_scheduled(ProblemReports::PURGE)!==false,'Could not confirm the existing report retention schedule.');
    return $summary;
}
