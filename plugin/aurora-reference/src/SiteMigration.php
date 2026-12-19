<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

/** Internal WordPress source snapshot for the private migration bundle. */
final class SiteMigration {
    public const IMPORT = 'tcrc_ca_private_migration';
    public const SUMMARY = 'tcrc_ca_private_migration_summary';

    public static function completed(string $proof): ?array {
        clear_draft_option_cache(self::IMPORT);
        clear_draft_option_cache(self::SUMMARY);
        return get_option(self::IMPORT,null)===$proof ? get_option(self::SUMMARY,null) : null;
    }

    private static function lock_administrator(\mysqli $connection,int $actor,array $roles,array $reviewed): void {
        global $wpdb;
        self::check($actor===get_current_user_id() && manage());
        $meta=self::checked_name($wpdb->usermeta);
        $res=self::query($connection,$wpdb->prepare("SELECT meta_key,meta_value FROM %i WHERE user_id=%d
             AND meta_key IN (%s,'session_tokens') ORDER BY umeta_id FOR UPDATE",$meta,$actor,$wpdb->get_blog_prefix().'capabilities'));
        $caps=null;$sessions=null;
        try {
            while ($row=$res->fetch_assoc()) {
                if ($row['meta_key']==='session_tokens') $sessions ??= maybe_unserialize($row['meta_value']);
                else $caps ??= maybe_unserialize($row['meta_value']);
            }
        } finally {$res->free();}
        self::check($caps===$reviewed && !empty($caps[Policy::ADMIN]));
        $effective=[];
        foreach (array_intersect_key($caps,$roles) as $role=>$enabled)
            $effective=array_merge($effective,$roles[$role]['capabilities']??[]);
        $effective=array_merge($effective,$caps);
        self::check(!empty($effective['manage_options']) && !empty($effective[Policy::MANAGE]));
        $token=wp_get_session_token();
        self::check($token!=='' && ($sessions[hash('sha256',$token)]['expiration']??0)>=time());
    }
    public static function administrator_capabilities(int $actor): array {
        global $wpdb;
        $meta=self::checked_name($wpdb->usermeta);
        $result=self::query($wpdb->dbh,$wpdb->prepare(
            "SELECT meta_value FROM %i WHERE user_id=%d AND meta_key=%s ORDER BY umeta_id LIMIT 1",
            $meta,$actor,$wpdb->get_blog_prefix().'capabilities'));
        try {$value=maybe_unserialize($result->fetch_row()[0]??null);}
        finally {$result->free();}
        self::check(is_array($value) && !empty($value[Policy::ADMIN]));
        return $value;
    }

    private static function check(bool $ok): void {
        if (!$ok) throw new \RuntimeException('WordPress migration source could not be verified.');
    }

    private static ?int $deadline = null;

    public static function bound_database_waits(?int $deadline=null): void {
        if ($deadline!==null) self::$deadline=$deadline;
        global $wpdb;
        $connection=$wpdb->dbh;
        self::check($connection instanceof \mysqli);
        self::execute($connection,'SET SESSION innodb_lock_wait_timeout=1, lock_wait_timeout=1');
    }

    private static function before_sql(\mysqli $connection): void {
        if (self::$deadline===null) return;
        $remaining=self::$deadline-hrtime(true);
        // Both supported server families use whole seconds for lock waits.
        check_migration($remaining>1_000_000_000,'The WordPress operation exceeded its request budget. Resume after checking the host limits.');
        global $wpdb;
        self::check($wpdb->dbh===$connection);
        $server=$wpdb->db_server_info();
        self::check(is_string($server) && $server!=='' && $wpdb->dbh===$connection);
        if (stripos($server,'MariaDB')!==false) {
            $milliseconds=intdiv($remaining,1_000_000);
            self::check(mysqli_query($connection,sprintf('SET SESSION max_statement_time=%d.%03d',
                intdiv($milliseconds,1000),$milliseconds%1000))===true);
        } else {
            $milliseconds=intdiv($remaining,1_000_000);
            self::check(mysqli_query($connection,'SET SESSION max_execution_time='.$milliseconds)===true);
        }
    }

    private static function execute(\mysqli $connection,string $sql,bool $exact=false): void {
        global $wpdb;
        self::before_sql($connection);
        self::check(mysqli_query($connection,$wpdb->remove_placeholder_escape($sql))===true);
        if ($exact) self::check($connection->warning_count===0 && $connection->affected_rows===1);
    }

    private static function query(\mysqli $connection, string $sql, bool $stream = false): \mysqli_result {
        global $wpdb;
        self::before_sql($connection);
        $rows = mysqli_query($connection, $wpdb->remove_placeholder_escape($sql),
                             $stream ? MYSQLI_USE_RESULT : MYSQLI_STORE_RESULT);
        self::check($rows instanceof \mysqli_result);
        return $rows;
    }

    private static function checked_name(string $value): string {
        self::check(preg_match('/\A[a-zA-Z0-9_]+\z/D', $value)===1);
        return $value;
    }

    private static function engine(\mysqli $connection, string $table): ?string {
        global $wpdb;
        $result = self::query($connection, $wpdb->prepare(
            'SELECT ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s', $table));
        try {
            return $result->fetch_row()[0] ?? null;
        } finally {
            $result->free();
        }
    }

    /**
     * Stream records to the caller's unpublished private staging writer.
     * Discard the entire component if any read or record verification fails.
     */
    public static function snapshot_wordpress(callable $emit): array {
        global $wpdb;
        $connection = $wpdb->dbh;
        self::check(manage() && !is_multisite() && $connection instanceof \mysqli);
        require_once __DIR__.'/SettingsProfile.php';
        self::execute($connection,'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ');
        self::before_sql($connection);
        self::check(mysqli_begin_transaction(
            $connection, MYSQLI_TRANS_START_READ_ONLY|MYSQLI_TRANS_START_WITH_CONSISTENT_SNAPSHOT));
        try {
            self::check(strcasecmp(self::engine($connection,$wpdb->options)??'','InnoDB')===0);
            $options = self::checked_name($wpdb->options);
            $option = static function(string $name) use ($connection,$options,$wpdb) {
                $result = self::query($connection,$wpdb->prepare(
                    "SELECT option_value FROM %i WHERE option_name=%s",$options,$name));
                try {
                    $raw = $result->fetch_row()[0] ?? null;
                    return $raw===null ? null : maybe_unserialize($raw);
                } finally {
                    $result->free();
                }
            };
            $rows = static function(string $table,array $order) use ($connection,$wpdb): \Generator {
                $engine = self::engine($connection,$table);
                if ($engine===null) return;
                self::check(strcasecmp($engine,'InnoDB')===0);
                $table=self::checked_name($table);
                $query=$order===['id']
                    ? $wpdb->prepare('SELECT * FROM %i ORDER BY id',$table)
                    : $wpdb->prepare('SELECT * FROM %i ORDER BY usage_day, research_mode',$table);
                $result=self::query($connection,$query,true);
                try {
                    while ($row = $result->fetch_assoc()) yield $row;
                } finally {
                    $result->free();
                }
            };

            $profile=SettingsProfile::migration_profile($option);
            $role = $option(wp_roles()->role_key)[Policy::ADMIN]['capabilities'] ?? null;
            self::check(is_array($role));
            $administrator = self::role_fingerprint($role);
            $prior=$option(self::SUMMARY);
            $provenance=$prior['ledger_sources']??[];
            if (isset($prior['historical_ledger'],$prior['source_site']))
                $provenance[$prior['historical_ledger']]??=$prior['source_site'];
            $project=$option('tcrc_ca_openai_project')??'';
            check_migration(is_string($project) && ($project==='' || preg_match('/\Aproj_[A-Za-z0-9_-]{1,100}\z/D',$project)),
                'Correct the saved OpenAI project ID in Provider settings before exporting.');
            $emit('source_authority',['site'=>$option('siteurl'),'ledger_sources'=>$provenance,'project'=>$project,'administrator'=>$administrator]);
            $emit('settings_profile',$profile);
            $counts = ProblemReports::migration_history($option,$rows,$emit);
            $counts['mock_usage'] = 0;
            foreach ($rows(self::historical_mock_table(),['usage_day','research_mode']) as $row) {
                $emit('mock_usage',$row);
                ++$counts['mock_usage'];
            }
            return $counts;
        } finally {
            mysqli_rollback($connection);
        }
    }
    public static function role_fingerprint(array $capabilities): string {
        // The predecessor excluded these retired capability keys from its proof.
        unset($capabilities['tcrc_ca_research'],$capabilities['tcrc_ca_advanced']);
        ksort($capabilities,SORT_STRING);
        return hash('sha256',serialize($capabilities));
    }

    public static function records(string $path, $hash=null): \Generator {
        $stream = fopen($path,'rb');
        self::check(is_resource($stream));
        try {
            while (($line=fgets($stream,16_000_002))!==false) {
                self::check(strlen($line)<=16_000_000 && str_ends_with($line,"\n"));
                if ($hash!==null) hash_update($hash,$line);
                $item=json_decode($line,true,64,JSON_THROW_ON_ERROR);
                self::check(is_array($item) && array_is_list($item) && count($item)===2 && is_string($item[0]));
                yield $item;
            }
            self::check(feof($stream));
        } finally {
            fclose($stream);
        }
    }

    private static function shape(array $row, array $fields): void {
        self::check(count($row)===count($fields) && !array_diff(array_keys($row),$fields));
    }

    private static function decode_row(string $kind, array $row): array {
        if ($kind==='problem_reports') {
            $row += ['source_site'=>null];
            self::shape($row,['id','actor','collections','issue','trace_state','created_at','expires_at','closed_at',
                'state','revision','original','original_sha','investigation','source_site']);
            self::check($row['source_site']===null || self::valid_source_site($row['source_site']));
            foreach (['original','investigation'] as $field) {
                if ($row[$field]!==null) {
                    $row[$field]=base64_decode($row[$field],true);
                    self::check(is_string($row[$field]));
                }
            }
            ProblemReports::check_migration_report($row);
        } elseif ($kind==='resolution_history') {
            self::shape($row,['id','collections','created_at','resolved_at','summary','cause','solution',
                'verification','correction_reference']);
            self::check(DocumentIntakeAdmin::id($row['id']));
        } else {
            self::check($kind==='mock_usage');
            self::shape($row,['usage_day','research_mode','questions']);
            self::check(in_array($row['research_mode'],['standard','advanced'],true) &&
                preg_match('/\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z/D',$row['usage_day'])===1);
        }
        if (isset($row['collections'])) {
            $collections = json_decode($row['collections'],true,32,JSON_THROW_ON_ERROR);
            self::check(is_array($collections) && array_is_list($collections));
            foreach ($collections as $collection)
                self::check(is_string($collection) && preg_match('/\A[a-z0-9][a-z0-9_-]{0,63}\z/D',$collection)===1);
            self::check(count($collections)===count(array_unique($collections)));
        }
        foreach (['actor','created_at','expires_at','closed_at','revision','resolved_at','questions'] as $field)
            if (isset($row[$field]))
                self::check(preg_match('/\A[0-9]{1,19}\z/D',(string)$row[$field])===1);
        return $row;
    }

    private static function valid_source_site($value): bool {
        return is_string($value) && strlen($value)<=255 && preg_match('~\Ahttps?://[^\s?#@]+\z~D',$value)===1
            && is_string(wp_parse_url($value,PHP_URL_HOST));
    }

    public static function review_wordpress(string $path,string $digest,?callable $checkpoint=null): array {
        self::check(manage());
        $profile = null;
        $retention = null;
        $seen_retention = false;
        $authority=null;
        $hash=hash_init('sha256');
        $counts = ['problem_reports'=>0,'resolution_history'=>0,'mock_usage'=>0];
        foreach (self::records($path,$hash) as [$kind,$row]) {
            if ($checkpoint!==null) $checkpoint();
            if ($kind==='source_authority') {
                self::check($authority===null && is_array($row) && (is_array($row['roles']??null) || preg_match('/\A[a-f0-9]{64}\z/D',(string)($row['administrator']??''))===1) && self::valid_source_site($row['site']??null));
                $project=$row['project']??'';
                check_migration(is_string($project) && ($project==='' || preg_match('/\Aproj_[A-Za-z0-9_-]{1,100}\z/D',$project)),
                    'The exported provider project ID is invalid.');
                $sources=$row['ledger_sources']??[];
                check_migration(is_array($sources),'Invalid historical source attribution.');
                foreach ($sources as $ledgerHash=>$site)
                    check_migration(is_string($ledgerHash) && preg_match('/\A[a-f0-9]{64}\z/D',$ledgerHash) &&
                        self::valid_source_site($site),'Invalid historical source attribution.');
                $authority=$row;
            } elseif ($kind==='settings_profile') {
                self::check($profile===null && is_array($row));
                $profile=$row;
            } elseif ($kind==='report_retention') {
                self::check(!$seen_retention);
                ProblemReports::check_migration_retention($row);
                $seen_retention=true;
                $retention=$row;
            } else {
                self::check(isset($counts[$kind]) && is_array($row));
                self::decode_row($kind,$row);
                ++$counts[$kind];
            }
        }
        self::check($profile!==null && $authority!==null && $seen_retention && hash_equals($digest,hash_final($hash)));
        return [$profile,$retention,$counts,$authority];
    }

    public static function require_empty_wordpress(): void {
        $defaults=library_defaults()+[ResearchDate::OPTION=>ResearchDate::defaults(),
            Planning::PROVIDER_OPTION=>Planning::provider_defaults(), Planning::BUDGET_OPTION=>Planning::budget_defaults(),
            PublishedResearch::INDEXED_OPTION=>PublishedResearch::INDEXED_DEFAULTS];
        check_migration(manage(),'Administrator access is required.');
        foreach ($defaults as $option=>$default)
            check_migration(get_option($option,$default)===$default,'This assistant already has configuration. Import requires a fresh assistant.');
        check_migration(ManagedProviderAdmin::project()==='' && get_option(AnswerPolicy::OPTION,null)===null &&
            get_option(ProblemReports::POLICY,null)===null && get_option(self::IMPORT,null)===null,
            'This assistant already has settings or an earlier import. Import requires a fresh assistant.');
        self::check_destination_database(true);
    }

    public static function check_destination_database(bool $empty=false): void {
        global $wpdb;
        check_migration(manage() && !defined('CUSTOM_USER_TABLE') && !defined('CUSTOM_USER_META_TABLE'),
            'Restore requires administrator access and standard WordPress user tables.');
        $connection=$wpdb->dbh;
        self::check($connection instanceof \mysqli && $connection->character_set_name()==='utf8mb4' &&
            strcasecmp(self::engine($connection,$wpdb->options)??'','InnoDB')===0);
        foreach (ProblemReports::migration_tables()+['mock_usage'=>self::historical_mock_table()] as $table) {
            $engine=self::engine($connection,$table);
            if ($engine===null) continue;
            self::check(strcasecmp($engine,'InnoDB')===0);
            if (!$empty) continue;
            $result=self::query($connection,$wpdb->prepare('SELECT 1 FROM %i LIMIT 1',self::checked_name($table)));
            try {check_migration($result->num_rows===0,'This assistant already has report or usage history. Import requires a fresh assistant.');} finally {$result->free();}
        }
    }

    private const HISTORY_COLUMNS = [
        'problem_reports'=>[
            'id'=>'char(32)', 'actor'=>'bigint unsigned', 'source_site'=>'varchar(255)', 'collections'=>'text',
            'issue'=>'varchar(40)', 'trace_state'=>'varchar(16)', 'created_at'=>'bigint', 'expires_at'=>'bigint',
            'closed_at'=>'bigint', 'state'=>'varchar(24)', 'revision'=>'bigint unsigned', 'original'=>'longblob',
            'original_sha'=>'char(64)', 'investigation'=>'longblob',
        ],
        'resolution_history'=>[
            'id'=>'char(32)', 'collections'=>'text', 'created_at'=>'bigint', 'resolved_at'=>'bigint',
            'summary'=>'varchar(240)', 'cause'=>'text', 'solution'=>'text', 'verification'=>'text',
            'correction_reference'=>'varchar(120)',
        ],
        'mock_usage'=>['usage_day'=>'date', 'research_mode'=>'varchar(8)', 'questions'=>'bigint unsigned'],
    ];
    private const REPORT_NULLABLE = ['source_site','closed_at','original','investigation'];

    private static function history_key(string $kind): array {
        return $kind==='mock_usage' ? ['usage_day','research_mode'] : ['id'];
    }

    // Called after the empty locking read. Its metadata lock lasts through commit or rollback.
    private static function verify_history_schema(\mysqli $connection, string $kind, string $table): void {
        global $wpdb;
        self::check(strcasecmp(self::engine($connection,$table)??'','InnoDB')===0);
        $expected=self::HISTORY_COLUMNS[$kind];
        $nullable=$kind==='problem_reports' ? self::REPORT_NULLABLE : [];
        $columns=self::query($connection,$wpdb->prepare('SHOW FULL COLUMNS FROM %i',$table));
        try {
            self::check($columns->num_rows===count($expected));
            while ($column=$columns->fetch_assoc()) {
                $name=$column['Field'];
                $type=$expected[$name]??null;
                self::check($type!==null && preg_replace('/^bigint\([0-9]+\)/','bigint',$column['Type'])===$type &&
                    $column['Null']===(in_array($name,$nullable,true)?'YES':'NO') && $column['Extra']==='');
                $text=str_starts_with($type,'char(') || str_starts_with($type,'varchar(') || $type==='text';
                self::check($text ? str_starts_with($column['Collation']??'','utf8mb4_') : $column['Collation']===null);
                unset($expected[$name]);
            }
            self::check(!$expected);
        } finally { $columns->free(); }
        $keys=self::query($connection,$wpdb->prepare("SHOW INDEX FROM %i WHERE Key_name='PRIMARY'",$table));
        $key=self::history_key($kind);
        try {
            self::check($keys->num_rows===count($key));
            while ($row=$keys->fetch_assoc()) {
                self::check((int)$row['Non_unique']===0 && $row['Sub_part']===null &&
                    ($key[(int)$row['Seq_in_index']-1]??null)===$row['Column_name']);
            }
        } finally { $keys->free(); }
    }

    private static function canonical_history_row(string $kind,array $row): array {
        $canonical=[];
        foreach (self::HISTORY_COLUMNS[$kind] as $name=>$type) {
            self::check(array_key_exists($name,$row));
            $value=$row[$name];
            self::check($value===null || is_int($value) || is_string($value));
            // Normalize the SQL driver's integer representation. Serialization preserves nulls and raw bytes.
            $canonical[]=$value===null ? null : (string)$value;
        }
        return $canonical;
    }

    private static function history_row_for_import(string $kind,array $row,string $source): array {
        $row=self::decode_row($kind,$row);
        if ($kind==='problem_reports') $row['source_site']??=$source;
        return $row;
    }

    private static function verify_stored_history(\mysqli $connection,array $tables,string $path,
            string $source,array $counts,string $digest,?callable $checkpoint): void {
        global $wpdb;
        $hash=hash_init('sha256');
        $seen=array_fill_keys(array_keys($counts),0);
        // Revisit the reviewed input one row at a time. A full key lookup uses the
        // destination index, and the key itself is included in the byte comparison.
        foreach (self::records($path,$hash) as [$kind,$row]) {
            if ($checkpoint!==null) $checkpoint();
            if (!isset($tables[$kind])) continue;
            $row=self::history_row_for_import($kind,$row,$source);
            $table=self::checked_name($tables[$kind]);
            $sql=$kind==='mock_usage'
                ? $wpdb->prepare('SELECT * FROM %i WHERE usage_day=%s AND research_mode=%s FOR UPDATE',
                    $table,$row['usage_day'],$row['research_mode'])
                : $wpdb->prepare('SELECT * FROM %i WHERE id=%s FOR UPDATE',$table,$row['id']);
            $stored=self::query($connection,$sql);
            try {
                self::check($stored->num_rows===1 &&
                    self::canonical_history_row($kind,$row)===self::canonical_history_row($kind,$stored->fetch_assoc()));
            } finally { $stored->free(); }
            ++$seen[$kind];
        }
        self::check(hash_equals($digest,hash_final($hash)) && $seen===$counts);
        foreach ($tables as $kind=>$table) {
            $stored=self::query($connection,$wpdb->prepare('SELECT COUNT(*) FROM %i',self::checked_name($table)));
            try { self::check((string)$stored->fetch_row()[0]===(string)$counts[$kind]); }
            finally { $stored->free(); }
        }
    }

    public static function apply_wordpress(array $plan,callable $handoff,?callable $checkpoint=null): array {
        global $wpdb;
        self::check(manage());
        ['wordpress'=>$path,'proofId'=>$proof,'counts'=>$counts,'before'=>$before,
            'after'=>$after,'checked'=>$checked,'target'=>$target,'actor'=>$actor,'summary'=>$summary]=$plan;
        if (self::completed($proof)!==null) return $counts;
        self::bound_database_waits();
        self::require_empty_wordpress();
        self::before_sql($wpdb->dbh);
        $tables = ProblemReports::migration_tables(true);
        if ($counts['mock_usage'] > 0) self::check(self::prepare_historical_mock_table());
        $connection = $wpdb->dbh;
        $encoding=self::query($connection,'SELECT @@character_set_client, @@character_set_connection, @@character_set_results');
        try {
            self::check($connection->character_set_name()==='utf8mb4' &&
                $encoding->fetch_row()===['utf8mb4','utf8mb4','utf8mb4']);
        } finally { $encoding->free(); }
        self::execute($connection,'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ');
        self::before_sql($connection);
        self::check(mysqli_begin_transaction($connection));
        $committed=false;
        $options=self::checked_name($wpdb->options);
        $read = static function($name) use ($options,$wpdb,$connection) {
            $r=self::query($connection,$wpdb->prepare(
                "SELECT option_value FROM %i WHERE option_name=%s FOR UPDATE",$options,$name));
            try {return $r->fetch_row()[0]??null;} finally {$r->free();}
        };
        $write = static function($sql) use ($connection) {
            self::execute($connection,$sql,true);
        };
        $save = static function($name,$value,$expected) use ($read,$connection,$options,$wpdb) {
            self::check($read($name)===($expected===null?null:maybe_serialize($expected)));
            $serialized=maybe_serialize($value);
            $sql=$wpdb->prepare("INSERT INTO %i (option_name,option_value,autoload) VALUES (%s,%s,'no')
                ON DUPLICATE KEY UPDATE option_value=%s",$options,$name,$serialized,$serialized);
            self::execute($connection,$sql);
            self::check($connection->warning_count===0 && $read($name)===$serialized);
        };
        try {
            $roles=wp_roles()->role_key;
            self::check($read(self::IMPORT)===null &&
                in_array($read('tcrc_ca_openai_project'),[null,''],true) &&
                $read($roles)===maybe_serialize($before[$roles]));
            self::check($read(BackendSetup::OPTION)===maybe_serialize([
                'site'=>basename(dirname($target['data'])),'release'=>basename($target['release'])]));
            self::check($read(self::SUMMARY)===null);
            foreach ($before as $name=>$value)
                self::check($read($name)===($value===null?null:maybe_serialize($value)));
            self::check($read('siteurl')===$plan['destination_site']);
            self::lock_administrator($connection,$actor,$before[$roles],$plan['capabilities']);
            // Creation is optional for zero usage. An existing table still
            // participates in the locking, schema and final count checks.
            $usage=self::historical_mock_table();
            if ($counts['mock_usage']>0 || self::engine($connection,$usage)!==null)
                $tables['mock_usage']=$usage;
            foreach ($tables as $kind=>$table) {
                $r=self::query($connection,$wpdb->prepare('SELECT 1 FROM %i LIMIT 1 FOR UPDATE',self::checked_name($table)));
                try {self::check($r->num_rows===0);} finally {$r->free();}
                self::verify_history_schema($connection,$kind,$table);
            }
            $hash=hash_init('sha256');
            foreach (self::records($path,$hash) as [$kind,$row]) {
                if ($checkpoint!==null) $checkpoint();
                if (!isset($tables[$kind])) continue;
                $row=self::history_row_for_import($kind,$row,$summary['source_site']);
                $nullable=$kind==='problem_reports' ? self::REPORT_NULLABLE : [];
                foreach ($row as $column=>$value) self::check($value!==null || in_array($column,$nullable,true));
                $table=self::checked_name($tables[$kind]);
                $write(match ($kind) {
                    'problem_reports'=>$wpdb->prepare(
                        'INSERT INTO %i (id, actor, collections, issue, trace_state, created_at, expires_at, closed_at,
                            state, revision, original, original_sha, investigation, source_site)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,IF(%d=1,NULL,%s),%s,%s,IF(%d=1,NULL,_binary %s),%s,IF(%d=1,NULL,_binary %s),%s)',
                        $table,$row['id'],$row['actor'],$row['collections'],$row['issue'],$row['trace_state'],
                        $row['created_at'],$row['expires_at'],(int)($row['closed_at']===null),$row['closed_at']??'',
                        $row['state'],$row['revision'],(int)($row['original']===null),$row['original']??'',
                        $row['original_sha'],(int)($row['investigation']===null),$row['investigation']??'',
                        $row['source_site']),
                    'resolution_history'=>$wpdb->prepare(
                        'INSERT INTO %i (id, collections, created_at, resolved_at, summary, cause, solution, verification,
                            correction_reference) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                        $table,$row['id'],$row['collections'],$row['created_at'],$row['resolved_at'],$row['summary'],
                        $row['cause'],$row['solution'],$row['verification'],$row['correction_reference']),
                    'mock_usage'=>$wpdb->prepare(
                        'INSERT INTO %i (usage_day, research_mode, questions) VALUES (%s,%s,%s)',
                        $table,$row['usage_day'],$row['research_mode'],$row['questions']),
                });
            }
            self::check(hash_equals($checked['wordpress'],hash_final($hash)));
            foreach ($after as $name=>$value) $save($name,$value,$before[$name]);
            $save(self::SUMMARY,$summary,null);
            $save(self::IMPORT,$proof,null);
            self::verify_stored_history($connection,$tables,$path,$summary['source_site'],$counts,$checked['wordpress'],$checkpoint);
            if ($checkpoint!==null) $checkpoint();
            $handoff();
            if ($checkpoint!==null) $checkpoint();
            self::before_sql($connection);
            $committed=mysqli_commit($connection);
            self::check($committed);
        } finally {
            if (!$committed) mysqli_rollback($connection);
            foreach ([...array_keys($after),ProblemReports::POLICY,self::IMPORT,self::SUMMARY] as $option)
                clear_draft_option_cache($option);
        }
        return $counts;
    }

    // Only predecessor backup and restore use the aggregate history table.
    private static function historical_mock_table(): string {
        global $wpdb;
        $name=$wpdb->prefix.'tcrc_ca_mock_usage';
        if (!preg_match('/^[A-Za-z0-9_]+$/D',$name)) throw new \RuntimeException('Invalid table name');
        return $name;
    }
    private static function prepare_historical_mock_table(): bool {
        global $wpdb;
        $t=self::historical_mock_table();
        $old=$wpdb->suppress_errors(true);
        try {
            $ddl=$wpdb->prepare(
                'CREATE TABLE IF NOT EXISTS %i (usage_day date NOT NULL, research_mode varchar(8) NOT NULL, questions bigint unsigned NOT NULL, PRIMARY KEY (usage_day, research_mode)) ENGINE=InnoDB',$t
            ).' '.$wpdb->get_charset_collate();
            return maybe_create_table($t,$ddl);
        } finally {$wpdb->suppress_errors($old);}
    }
}
