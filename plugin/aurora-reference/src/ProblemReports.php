<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

final class ProblemReports {
    public const POLICY='tcrc_ca_problem_report_retention';
    public const ACTION='tcrc_ca_problem_report';
    public const PURGE='tcrc_ca_purge_problem_reports';
    public const LIFETIME=43200;
    public const MAX_ORIGINAL=4608000;
    public const MAX_POST=6200000;
    private const KIND='tcrc-problem-report-v1';
    private const STATES=['New','Investigating','Awaiting information','Resolved','Closed'];

    public static function configured_days(): ?int {
        return self::policy_days(get_option(self::POLICY,null));
    }
    private static function inherited_retention_days($summary): ?int {
        $retention=$summary['retention']??null;
        $days=$retention['days']??null;
        return ($retention['requires_adoption']??false)===true && is_int($days) && $days>=1 && $days<=3650
            ? $days : null;
    }

    private static function pending_retention_days(): ?int {
        return self::inherited_retention_days(get_option('tcrc_ca_private_migration_summary',null));
    }

    private static function policy_days($policy): ?int {
        return is_array($policy)&&is_int($policy['adopted_by']??null)&&$policy['adopted_by']>0
            &&is_int($policy['days']??null)&&$policy['days']>=1&&$policy['days']<=3650 ? $policy['days'] : null;
    }
    private static function check(bool $ok): void {
        if (!$ok) throw new \RuntimeException('Invalid archived report.');
    }

    private static function table(): string {global $wpdb;return $wpdb->prefix.'tcrc_problem_reports';}
    private static function history_table(): string {global $wpdb;return $wpdb->prefix.'tcrc_resolution_history';}

    /** Export retained bytes and original dates from a single source snapshot. */
    public static function migration_history(callable $option, callable $rows, callable $emit): array {
        $policy = $option(self::POLICY);
        $summary=$option('tcrc_ca_private_migration_summary');
        if ($policy===null && ($days=self::inherited_retention_days($summary))!==null)
            $policy=['days'=>$days,'adopted_by'=>$summary['retention']['source_adopter']];
        self::check($policy===null || self::policy_days($policy)!==null);
        $emit('report_retention', $policy);
        $counts = ['problem_reports'=>0,'resolution_history'=>0];
        foreach ($rows(self::table(),['id']) as $row) {
            self::check_migration_report($row);
            foreach (['original','investigation'] as $field)
                if ($row[$field]!==null) $row[$field] = base64_encode($row[$field]);
            $emit('problem_reports', $row);
            ++$counts['problem_reports'];
        }
        foreach ($rows(self::history_table(),['id']) as $row) {
            self::check(DocumentIntakeAdmin::id($row['id']));
            $emit('resolution_history', $row);
            ++$counts['resolution_history'];
        }
        return $counts;
    }

    public static function check_migration_report(array $row): void {
        self::check(DocumentIntakeAdmin::id($row['id']));
        if ($row['state']==='Deleted') {
            self::check($row['original']===null && $row['original_sha']==='' && $row['investigation']===null &&
                (int)$row['actor']===0 && $row['collections']==='[]' && $row['issue']==='' &&
                $row['trace_state']==='' && (int)$row['created_at']===0 && $row['closed_at']===null);
        } elseif ($row['state']==='Source deleted') {
            self::check($row['original']===null && $row['original_sha']==='' && $row['investigation']===null);
        } else {
            self::check(in_array($row['state'],self::STATES,true) && (int)$row['actor']>0 &&
                is_string($row['original']) && hash_equals($row['original_sha'],hash('sha256',$row['original'])));
            $original = json_decode($row['original'],true,64,JSON_THROW_ON_ERROR);
            self::check(($original['operation']??null)===$row['id'] &&
                ($original['collections']??null)===json_decode($row['collections'],true,32,JSON_THROW_ON_ERROR));
            if ($row['investigation']!==null) json_decode($row['investigation'],true,64,JSON_THROW_ON_ERROR);
        }
    }

    public static function migration_tables(bool $create = false): array {
        if ($create) self::check(self::install() && self::install_history());
        return ['problem_reports'=>self::table(), 'resolution_history'=>self::history_table()];
    }

    public static function check_migration_retention($policy): void {
        self::check($policy===null || self::policy_days($policy)!==null);
    }

    private static function install_history(): bool {
        global $wpdb;
        $table=self::history_table();
        $charset=$wpdb->get_charset_collate();
        $ddl=$wpdb->prepare("CREATE TABLE IF NOT EXISTS %i (
            id char(32) NOT NULL,
            collections text NOT NULL,
            created_at bigint NOT NULL,
            resolved_at bigint NOT NULL,
            summary varchar(240) NOT NULL,
            cause text NOT NULL,
            solution text NOT NULL,
            verification text NOT NULL,
            correction_reference varchar(120) NOT NULL,
            PRIMARY KEY (id),
            KEY created_at (created_at)
        ) ENGINE=InnoDB",$table).' '.$charset;
        return self::private_query(static fn()=>maybe_create_table($table,$ddl));
    }

    private static function install(): bool {
        global $wpdb;
        $table=self::table();
        $charset=$wpdb->get_charset_collate();
        require_once ABSPATH.'wp-admin/includes/upgrade.php';
        $ddl=$wpdb->prepare("CREATE TABLE IF NOT EXISTS %i (
            id char(32) NOT NULL,
            actor bigint unsigned NOT NULL,
            source_site varchar(255) DEFAULT NULL,
            collections text NOT NULL,
            issue varchar(40) NOT NULL,
            trace_state varchar(16) NOT NULL,
            created_at bigint NOT NULL,
            expires_at bigint NOT NULL,
            closed_at bigint DEFAULT NULL,
            state varchar(24) NOT NULL,
            revision bigint unsigned NOT NULL DEFAULT 0,
            original longblob NULL,
            original_sha char(64) NOT NULL,
            investigation longblob NULL,
            PRIMARY KEY (id),
            KEY report_status (state,created_at),
            KEY report_closed (closed_at),
            KEY capsule_expiry (expires_at)
        ) ENGINE=InnoDB",$table).' '.$charset;
        return self::private_query(static fn()=>maybe_create_table($table,$ddl));
    }

    private static function private_query(callable $query) {
        global $wpdb,$EZSQL_ERROR;
        $previous=$wpdb->suppress_errors(true);
        // WordPress's optional query profiler stores SQL, including bound payloads.
        // Suppress its query log for these private statements.
        $offset=count($wpdb->queries??[]);
        // wpdb also records failed SQL before checking suppress_errors.
        $errorOffset=count($EZSQL_ERROR??[]);
        try{return $query();}
        finally{
            if(isset($wpdb->queries)&&count($wpdb->queries)>$offset)
                array_splice($wpdb->queries,$offset);
            if(isset($EZSQL_ERROR)&&count($EZSQL_ERROR)>$errorOffset)
                array_splice($EZSQL_ERROR,$errorOffset);
            $wpdb->last_query='';
            $wpdb->last_result=[];
            $wpdb->last_error='';
            $wpdb->suppress_errors($previous);
        }
    }
    private static function cites_document($entry, string $revision): bool {
        if (is_string($entry)) return $entry===$revision || str_starts_with($entry,$revision.':');
        if (!is_array($entry)) return false;
        foreach ($entry as $key=>$value) {
            if (self::cites_document($key,$revision) || self::cites_document($value,$revision)) return true;
        }
        return false;
    }

    public static function erase_document_payloads(string $revision): void {
        global $wpdb;
        self::private_query(static function() use ($wpdb,$revision) {
            $table=self::table();
            $exists=$wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($table)));
            self::check($wpdb->last_error==='');
            if ($exists!==$table) return;
            $cursor='';
            do {
                $rows=$wpdb->get_results($wpdb->prepare(
                    'SELECT id, original, original_sha, investigation FROM %i
                     WHERE id > %s AND (original IS NOT NULL OR investigation IS NOT NULL) ORDER BY id LIMIT 20',
                    $table,$cursor),ARRAY_A);
                self::check(is_array($rows) && $wpdb->last_error==='');
                foreach ($rows as $row) {
                    $cursor=$row['id'];
                    foreach (['original','investigation'] as $field) {
                        if ($row[$field]===null) continue;
                        if ($field==='original') self::check(hash_equals($row['original_sha'],hash('sha256',$row[$field])));
                        $payload=json_decode($row[$field],true,64,JSON_THROW_ON_ERROR);
                        if (!self::cites_document($payload,$revision)) continue;
                        $saved=$wpdb->query($wpdb->prepare(
                            "UPDATE %i SET original=NULL, original_sha='', investigation=NULL,
                             state='Source deleted', revision=revision+1 WHERE id=%s",$table,$cursor));
                        self::check($saved===1);
                        break;
                    }
                }
            } while (count($rows)===20);
        });
    }

    public static function purge(): void {
        global $wpdb;
        $table=self::table();
        $days=self::configured_days()??self::pending_retention_days();
        if ($days===null) return;
        $now=time();
        $completed=false;
        try {
            $completed=self::private_query(static function()use($wpdb,$table,$now,$days): bool {
                $erased=$wpdb->query($wpdb->prepare(
                    "UPDATE %i SET original=NULL, original_sha='', investigation=NULL, actor=0, collections='[]',
                     issue='', trace_state='', created_at=0, closed_at=NULL, state='Deleted', revision=revision+1, expires_at=%d
                     WHERE closed_at IS NOT NULL AND closed_at<=%d",
                    $table,$now+self::LIFETIME,$now-$days*86400));
                $deleted=$wpdb->query($wpdb->prepare(
                    "DELETE FROM %i WHERE state='Deleted' AND expires_at<=%d",$table,$now));
                return $erased!==false && $deleted!==false;
            });
        } catch (\Throwable $error) {
            // The private query boundary has cleared SQL and payload diagnostics.
        }
        if (!$completed) error_log('Aurora Reference Lite could not complete historical report retention.');
    }
}

add_action(ProblemReports::PURGE,[ProblemReports::class,'purge']);
