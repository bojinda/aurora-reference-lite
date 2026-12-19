<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

require_once __DIR__.'/AssistantRemoval.php';

final class BackendSetup {
    use AssistantRemoval;
    private const STAGING_1 = '12c7fcebba1ae205c0c688ada8c12564f4d9f76f0938bab0baec716baeb98e97';
    private const STAGING_2 = 'a6beef82964035c8a72c50ebb15a97e76cb942c53761f6821934bf34f1480cc3';
    private const STAGING_3 = '3fc89ad6f9b28dcb07a13a41187eb902b259f7d29d24e08e3ea06fd13220cd77';
    private const HOSTED_ASK = 'a952dd48f90b9a89b910b8c56b36dd89327e644fd71f711f9c7a7f90d7e18432';
    private const MIGRATION_PREFLIGHT = 'fd12f036358d2e787ce801afbdbe6391527254db4946bc649f5b90c2daa04d25';
    private const MIGRATION_CLI = '5968a200f590734054d370a7fd8fdbb4b0f186dad7057f485e3c9d02eae82105';
    private const MIGRATION_INTERFACE = '5803b2fea724993a7d30666068f2303ae5a94e06173ee8c840199975a935e5be';
    private const MIGRATION_CHECKED = 'cc0210bfc4a5dc47be5cfe244432d8be507526c670c9517d14f1bce17db74a83';
    private const MIGRATION_ACCOUNTING = '38f1458b484edc7e45759a680493a7ad174bb694ed937b7456fcb72656967a30';
    private const AURORA_DOWNSTREAM_WHEELS = 'ec54ec7bb918bf031e2ce282225e05073574c55724afbc21835643b7816f700a';
    private const AURORA_WHEEL_FREE = '5db91ffc33b05b6dc8df24afe8efcbf580d1f7caebba5f58c1b52ce053f52de2';
    private const AURORA_LITE_095_ACCEPTED = '646b279e8d8c568195a9c9c6cdaffb9546c95a5931cbb97db389325ef89fb0b9';
    private const AURORA_LITE_095_GUEST = 'dd76597a13dde017ccc16b17bfec93f8c86c450df9787f756bd67ef81a406f34';
    private const AURORA_LITE_095_SIGNED_IN = '4c348c696c2711f66a0c4db1f5724b4cdbf2f6c0b1781bb8c66ceca10e5d0fae';
    private const AURORA_LITE_094_FINAL = '210158fae5b84287345602d51431cfea6200ea0c9c22f6fad093597bd701d895';
    private const AURORA_LITE_094_INSPECTION = 'd3dc0e3d923ef4a1a1466c75b65a54c4655a477b87450bd3088a18f7519e9de0';
    private const AURORA_OPERATOR_STARTUP = 'f1cab5be443f9395f930b8669ff581c847d9d1a8f073fb9f5bc7005890da9403';
    private const AURORA_WIZARD = '1ee838d79531a3a7e2cdce93a39825aaf5f1f280332fa66452786e1ad652001b';
    private const AURORA_SPENDING = 'de1380a02b611e3e1ae90fa7cf6cf707c56d967c37c9b935f44ebcd90ecfaf83';
    private const AURORA_WORKSPACE = 'de5f0e0c8ce8d98572dd892624fd16506b323c084e1829dab29a0a27657e5963';
    private const AURORA_PUBLICATION_INTEGRITY = [
        self::AURORA_WHEEL_FREE,
        self::AURORA_DOWNSTREAM_WHEELS,
        '3996a93916a51dc1c582132cfe9b30045fe2a4bff3558bdc81bfe4985c598038',
        '34f11d234efe6468cdcad9bb79ee4ccddb6aded8b20ebdd52a6132366340c5de',
        'd9065fad9dca45ce52d5e6206d42d34dadf6c06d32e0925cef610d86f23abc02',
    ];
    private const AURORA_OPENAI_ONLY = 'cae748462ff6f8ef80c542cc27c1a86d0b6a0b73319475ce8e98eb9dbf2bbb3e';
    private const AURORA_DATE_ONLY = 'edf050639e996a22e84ff41d381becc66217a58a8af6342b908cf31c0c4aa15a';
    private const AURORA_EXCERPTS = 'f5396bed49bc26b787c5c73b53053b4e1f15ff9563fd0a44dd2d5308e7f8daed';
    private const AURORA_PUBLISHED = 'ade39925897d72d268ecdffdb78f94db643bb703a2c42fc479d869cd4dd6fb88';
    private const AURORA_ADMIN_ONLY = '5c49dd36b6ccebfc9ffbd7ec2bc920e67711ede2c2fe3323ca07ce1b0fd9750d';
    private const AURORA_ADMIN_ASK = '393698207840d3e343200b639598678b65ab644b11c59b48f295b0137b194ae0';
    private const AURORA_FOUNDATION = 'dedaf7a53f8e0d9efa2fe41fc661bcfc1284ef1d67c0bdb866bb27f0c197d916';
    private const RECOVERY = [
        self::AURORA_LITE_095_ACCEPTED=>'Aurora Reference Lite 0.9.5',
        self::AURORA_LITE_095_GUEST=>'Aurora Reference Lite 0.9.5 website checkpoint',
        self::AURORA_LITE_095_SIGNED_IN=>'Aurora Reference Lite 0.9.5 signed-in checkpoint',
        self::AURORA_LITE_094_FINAL=>'Aurora Reference Lite 0.9.4',
        self::AURORA_LITE_094_INSPECTION=>'Aurora Reference Lite 0.9.4 inspection checkpoint',
        self::AURORA_OPERATOR_STARTUP=>'Aurora Reference Lite operator startup checkpoint',
        self::AURORA_WIZARD=>'Aurora Reference Lite guided setup',
        self::AURORA_SPENDING=>'Aurora Reference Lite spending checkpoint',
        self::AURORA_WORKSPACE=>'Aurora Reference Lite workspace',
        self::AURORA_WHEEL_FREE=>'wheel-free Aurora Reference Lite',
        self::AURORA_DOWNSTREAM_WHEELS=>'wheel-based Aurora Reference Lite',
        self::AURORA_PUBLICATION_INTEGRITY[2]=>'official-wheel Aurora Reference Lite',
        self::AURORA_PUBLICATION_INTEGRITY[3]=>'licensed Aurora Reference Lite',
        self::AURORA_PUBLICATION_INTEGRITY[4]=>'Aurora publication integrity',
        self::AURORA_OPENAI_ONLY=>'OpenAI-only Aurora',self::AURORA_DATE_ONLY=>'date-only Aurora',self::AURORA_EXCERPTS=>'canonical-excerpt Aurora',self::AURORA_PUBLISHED=>'published-only Aurora',self::AURORA_ADMIN_ONLY=>'Aurora administrator policy',self::AURORA_ADMIN_ASK=>'administrator Ask',self::AURORA_FOUNDATION=>'Aurora Reference foundation',
        self::MIGRATION_CHECKED=>'previous private migration',
        self::MIGRATION_CLI=>'private migration CLI',self::MIGRATION_PREFLIGHT=>'migration preflight',
        self::HOSTED_ASK=>'hosted Ask',self::STAGING_3=>'staging.3'];
    private const PREDECESSORS = [
        'd3876297deaa54d020f1bdf3b2ee3e7e494f92a2da5564c3e97d84116b75017d',
        '1598a834233bc061b66f7acb6fb40aac2f0db362dade85fe1ce61f455fe1df63',
        '3346744acbe218180c05b1fb8721b0f7d33ccf7831f879be6f14a1e395f24da4',
        'dbd651df6ee299de3e319a5e2327488efb832e2677bc491e3b8a98fc0daaf16d',
        'cfcefcd05963f20f987d9bcc8712c102813b81a1f4bbbae39ccaf1d4d837e68f','5aaeae6e340a0c031d0cb720094435f263bdfa0f906ab462920dce7bd1936f7c','3d3d63f2b11b7c84110ab586bdae382dfdc4a1abac0bd330aca58ed706c820c2','5554fa1124f04414bf63b565b321b752f9eee4f717d70917a4099f6260eb95f2','fa7dbfc3c31a7138896e1803347864aaad8fbcf1ec8f53048cd47e3528e36775','5f8cfee15310714f599aaf40d777a50ad10dc7e688ed73dfee12ef4bc578ae21','7cff6c9fa8b6be246b72a45400954f0575537dfb458c86256d8b40b82326fbe2','dca28c7e897583a3c439651d7d030b02c0451d9ba904abe8ab2d5597c0d80ee5',self::AURORA_LITE_095_ACCEPTED,self::AURORA_LITE_095_GUEST,self::AURORA_LITE_095_SIGNED_IN,self::AURORA_LITE_094_FINAL,self::AURORA_LITE_094_INSPECTION,self::AURORA_OPERATOR_STARTUP,self::AURORA_WIZARD,self::AURORA_SPENDING,self::AURORA_WORKSPACE,...self::AURORA_PUBLICATION_INTEGRITY,self::AURORA_OPENAI_ONLY,self::AURORA_DATE_ONLY,self::AURORA_EXCERPTS,self::AURORA_PUBLISHED,self::AURORA_ADMIN_ONLY,self::AURORA_ADMIN_ASK,self::AURORA_FOUNDATION,self::STAGING_1,self::STAGING_2,self::STAGING_3,self::HOSTED_ASK,
        self::MIGRATION_PREFLIGHT,self::MIGRATION_CLI,self::MIGRATION_INTERFACE,self::MIGRATION_CHECKED,self::MIGRATION_ACCOUNTING,
        '2b4b295ce55734aea8535e7c7d5efca97b3a066067eead0db5a5350e9d4d6fbc',
        '5a64bece5c87824ca1f17b655b925ca388e7b9d06e3519e4d0d4dab50e95a626',
        '9df83f31f867335779505fadfa7ca6d9bdeb266acd3ea01be607144330623ff2',
        'eab4774bffc67533444f7dabc7db6f0810a7f8f01041a2b7e71eec5e5e7c7762',
        'c4730f5abc42ca58e8162f5a42f3fea392deb4601977d235c3339b66422f2722',
        '7e532f51b259f87572d3b090ac84f28621d7eee0856f8177371002c70cc3dc82',
        '823b13341f4d93b248eea3cce66860777ddca490c3bc304d66668e1c61a5f271',
        'a38246ab301a687f1951eed30491e704a9f3325fc65e769c34c8828109ec787d',
        '4f93c7074910862bb580d439c45a7705f3032a88163fd769c4bd539f22d56f94',
        '5ff5ac3ac81a4a92cfeb168cc6578310ac5db83d1dc2cc53fd8803866dc1d798',
        '8ab1d498af4c3abd4012a8c097d80840199eeb96a3094952979f51ead4e40ca6',
        '1b287e25dc0b3bee4585db38a4f7ceaf3358105f13fdb338c13d945ac7dc6594',
        'fee8ce9221680f431a6aa7a22d2fbed2da3ffe60c584c8e8a9c6c709e3702dfa',
        '1664ed6b57294655770c2bdfffe881a0c49d561c81261441ca7ffc2ae7d0fff8',
        'd47f5abe2c539daf09a33cd92d900668d9fcd72f631d0fd9dbc22f58d6ba3b02',
        '33aa58ca5e86ff4e43a4c47e4d72a61d241c6c4db96725de11e02400652bee4f',
        'cf0c9b705f0293b424628f009574f2c3fd87a520b092bbcc0a3f72bf2aeec2f0',
        'b744accc4370a9750080404588f748134514ed3666cdb48fbcb7994a5c5d028f',
        '4c1c5a0efd73dc59e82ca940579d4bbff13bf2f4b3fb59c302f578431681b437',
        '39d9d35b7281744b9be696251dabe34dae9ffc7f480ac1e8d6105024c1207738',
        '75c19a82d7f05c7c4747311cbb1932d63eaf94e0f8d0f05b75814940ce71c593',
        'fee2de5e3e7ee24dc7b02ff874966862a36b38560c0402b460eaa65043e9bf9a',
        '38ad6623e7be1f5a11f2db75d2eea696e9388db6cf138d4c6fbaea79f9853452',
        '31534ced6ec3dcdda13b48a1ed1d5c63961faf4debcfab8f4bfc977ba3b1bd39',
        'a6d655d7a3e814ad1c64bca4151a4f3e267f879fbee0e9e54609ef84cf1ac55b',
        'd4b66898872380c59251aae25a870547195df5d355d140a4db2f008ee8ca49f5',
        'd836c904b09d9c403e2bf902fc7fa4c9d13a855a030093b66a2f12789ae6dba4',
        'd398488d5f69c1a32d99d3fb39a7c3edd74b0526b4872e2aa7944ad07f7649ce'];
    public const OPTION = 'tcrc_ca_managed_backend';
    public const ACTION = 'tcrc_ca_backend_setup';
    public const WORK = 'tcrc_ca_process_documents';
    public const PDF = 'tcrc_ca_published_pdf';

    public static function packaged(): bool {
        return defined('TCRC_CA_BACKEND_RELEASE');
    }

    public static function site(): bool {
        return self::packaged() && !is_multisite() && is_ssl();
    }

    private static function root(): ?string {
        if (!self::site()) return null;
        $root = wp_unslash($_SERVER['DOCUMENT_ROOT'] ?? '/');
        if (!is_string($root) || str_contains($root,"\0")) return null;
        $document = realpath($root);
        $wordpress = realpath(ABSPATH);
        if (!$document || !$wordpress ||
            ($wordpress !== $document && !str_starts_with($wordpress, $document.'/'))) return null;
        $site = substr(hash('sha256', $wordpress."\n".site_url()), 0, 24);
        $name = '.aurora-ref-'.$site;
        if (defined('AURORA_REFERENCE_PRIVATE_PARENT')) {
            // Set by the server operator in wp-config.php. Use an existing,
            // account-private directory outside every web-served location.
            $parent = constant('AURORA_REFERENCE_PRIVATE_PARENT');
            if (!is_string($parent) || !str_starts_with($parent, '/') || str_contains($parent, "\0") ||
                !self::private_dir($parent) || !wp_is_writable($parent)) return null;
            $web_roots = [$document, $wordpress];
            if (defined('WP_CONTENT_DIR')) $web_roots[] = realpath(WP_CONTENT_DIR);
            foreach ($web_roots as $web) {
                if (!$web || $parent === $web || str_starts_with($parent, rtrim($web, '/').'/') ||
                    str_starts_with($web, rtrim($parent, '/').'/')) return null;
            }
            $root = $parent.'/'.$name;
            if (is_link($root) || (file_exists($root) && !self::private_dir($root))) return null;
        } else {
            if (!preg_match('~\A(/[^\x00]+?)/www/[^/]+/public_html(?:/[^/]+)*\z~D', $document, $parts)) return null;
            $root = $parts[1].'/'.$name;
        }
        $socket = $root.'/data/tmp/ask-'.str_repeat('a', 22).'/s';
        return strlen($socket) <= 107 && preg_match('~\A/[a-zA-Z0-9_./-]+\z~D', $socket) === 1 ? $root : null;
    }

    private static function private_dir(string $path): bool {
        return is_dir($path) && realpath($path) === $path && (fileperms($path) & 0777) === 0700;
    }

    private static function private_file(string $path): bool {
        return is_file($path) && realpath($path) === $path && (fileperms($path) & 0777) === 0600;
    }

    public static function config(): ?array {
        $root = self::root();
        if ($root === null) return null;
        $data = $root.'/data';
        $release = $root.'/releases/'.TCRC_CA_BACKEND_RELEASE;
        $pending = $data.'/manifest.sha256';
        if (file_exists($pending) || is_link($pending)) {
            if (!self::private_file($pending)) return null;
            $manifest = trim((string) @file_get_contents($pending,false,null,0,65));
            $imported = get_option('tcrc_ca_private_migration','');
            if (preg_match('/\A[a-f0-9]{64}\z/D',$manifest)!==1 ||
                (!is_string($imported) || !str_starts_with($imported,$manifest.':'))) return null;
        }
        if (get_option(self::OPTION) !== ['site' => basename($root), 'release' => TCRC_CA_BACKEND_RELEASE]) return null;
        foreach ([$root, $root.'/releases', $release, $data, $data.'/documents', $data.'/provider',
                  $data.'/tmp'] as $path) {
            if (!self::private_dir($path)) return null;
        }
        foreach ([$data.'/provider/live.sqlite', $data.'/provider/owner.lock', $release.'/ready.json'] as $file) {
            if (!self::private_file($file)) return null;
        }
        $ready = self::json_file($release.'/ready.json');
        if (($ready['release'] ?? null) !== TCRC_CA_BACKEND_RELEASE) return null;
        return ['python' => $release.'/venv/bin/python', 'script' => $release.'/knowledge/document_cli.py',
                'storage' => $data.'/documents', 'chunker' => $release.'/contract_chunker.py',
                'tokenizer' => $release.'/cl100k_base.tiktoken', 'temp' => $data.'/tmp', 'release' => $release];
    }

    private static function json_file(string $path): ?array {
        $raw = @file_get_contents($path, false, null, 0, 65536);
        $data = is_string($raw) ? json_decode($raw, true) : null;
        return is_array($data) ? $data : null;
    }

    private static function execute(array $command, string $cwd, int $seconds, ?string $temp = null, $worker_lock = null): array {
        $stream = DocumentProcess::run($command, $cwd, $seconds, null, [], $temp, $worker_lock);
        if (!is_resource($stream)) return ['error' => 'process_unavailable'];
        try {
            $decoded = json_decode((string) stream_get_contents($stream, 4097), true);
            return is_array($decoded) ? $decoded : ['error' => 'process_unavailable'];
        } finally {
            fclose($stream);
        }
    }

    private static function operation(array $config, string $name, $worker_lock = null, array $extra = []): array {
        $release = $config['release'];
        return self::execute([$config['python'], '-I', '-S', '-B', $release.'/knowledge/managed_backend.py',
            $name, $release, dirname($config['storage']), TCRC_CA_BACKEND_RELEASE, ...$extra], $release, 10, $config['temp'], $worker_lock);
    }

    private static function committed_migration_manifest(): string {
        $marker=get_option('tcrc_ca_private_migration','');
        return is_string($marker) && preg_match('/\A([a-f0-9]{64}):[a-f0-9]{64}\z/D',$marker,$parts)===1 ? $parts[1] : '';
    }

    private static function migration_pending(string $root): bool {
        $marker = $root.'/data/manifest.sha256';
        return (bool)glob($root.'/migration-stage-*') ||
            ((file_exists($marker) || is_link($marker)) &&
             (!self::private_file($marker) || !str_starts_with((string)get_option(SiteMigration::IMPORT,''),
                trim((string)file_get_contents($marker)).':')));
    }

    public static function migration_handoff_pending(string $root): bool {
        clear_draft_option_cache(SiteMigration::IMPORT);
        if (self::migration_pending($root)) return true;
        $parked=glob($root.'/migration-empty-*');
        if ($parked===false) return true;
        $committed=self::committed_migration_manifest();
        foreach ($parked as $path) {
            if ($committed==='' || $path!==$root.'/migration-empty-'.$committed ||
                !self::private_dir($path) || !self::private_dir($root.'/data')) return true;
        }
        return false;
    }

    /** The reviewed ZIP control can use the retained compatible interpreter. */
    private static function emergency_pause(int $actor): array {
        $root = self::root();
        if ($root === null || self::selection() !== ['site'=>basename($root), 'release'=>TCRC_CA_BACKEND_RELEASE])
            return ['error'=>'installed_release_mismatch'];
        $pending=$root.'/data/manifest.sha256';
        if (is_file($pending) &&
            !str_starts_with((string)get_option(SiteMigration::IMPORT,''),trim((string)file_get_contents($pending)).':'))
            return ['error'=>'migration_pending'];
        return self::pause_with_runtime($root, self::STAGING_3, $actor);
    }

    private static function pause_with_runtime(string $root, string $runtime, int $actor, $setup_lock = null): array {
        $release = $root.'/releases/'.$runtime;
        $data = $root.'/data';
        foreach ([$root, $root.'/releases', $release, $data, $data.'/provider', $data.'/tmp'] as $directory) {
            if (!self::private_dir($directory)) return ['error'=>'private_storage_unavailable'];
        }
        foreach ([$release.'/ready.json', $data.'/provider/live.sqlite', $data.'/provider/owner.lock'] as $file) {
            if (!self::private_file($file)) return ['error'=>'previous_unavailable'];
        }
        $tool = dirname(__DIR__).'/backend/knowledge/managed_backend.py';
        $operation = $setup_lock === null ? 'emergency-pause' : 'pause-for-update';
        return self::execute([$release.'/venv/bin/python', '-I', '-S', '-B', $tool, $operation,
            $release, $data, TCRC_CA_BACKEND_RELEASE, $runtime, (string)$actor, self::committed_migration_manifest()],
            $release, 15, $data.'/tmp', $setup_lock);
    }

    /** Use the same release/owner fence as replacement for exclusive controls. */
    public static function provider_control(array $request, ?callable $after_guard = null, ?callable $refresh = null): array {
        self::selection();
        $config = self::config();
        if ($config === null) return $request['action'] === 'pause' ? self::emergency_pause($request['actor'])
            : ['error'=>'installed_release_mismatch'];
        $release = $config['release'];
        $data = dirname($config['storage']);
        $lock = null;
        try {
            if ($request['action']==='pause') $request['migration_manifest']=self::committed_migration_manifest();
            if (!in_array($request['action'], ['status','state','query-status','research-status','pause','migration-history'], true)) {
                $lock = self::lock_file($data.'/provider/owner.lock');
                if (!is_resource($lock) || !flock($lock, LOCK_EX|LOCK_NB)) return ['error'=>'accounting_busy'];
                self::selection();
                if (self::config() !== $config) return ['error'=>'selection_changed'];
            }
            $context = $refresh === null ? [] : $refresh();
            if ($refresh !== null && !$context) return ['error'=>'wordpress_prerequisites'];
            $command = [$config['python'], '-I', '-S', '-B', $release.'/knowledge/managed_backend.py',
                'provider-control', $release, $data, TCRC_CA_BACKEND_RELEASE];
            $result = DocumentProcess::run_json($command, $release, $config['temp'], $request + $context, $lock, 1_000_000);
            if ($request['action'] === 'pause' && in_array($result['error'] ?? '', ['process_unavailable','readiness_failed','dependencies_mismatch','environment_mismatch'], true))
                return self::emergency_pause($request['actor']);
            if ($refresh !== null && ($result['saved'] ?? false) === true && $refresh() !== $context) {
                $paused = DocumentProcess::run_json($command, $release, $config['temp'],
                    ['action'=>'pause', 'actor'=>$request['actor'],
                        'migration_manifest'=>self::committed_migration_manifest()], $lock);
                return ['error'=>($paused['saved'] ?? false) ? 'stale_control' : 'unconfirmed'];
            }
            if ($after_guard !== null && ($result['saved'] ?? false) === true) return $after_guard();
            return $result;
        } finally {
            if (is_resource($lock)) fclose($lock);
        }
    }

    public static function migration_cleanup_data(): ?string {
        if (isset(self::selection()['removal'])) return null;
        $root=self::root();
        return $root!==null && self::private_dir($root) ? $root.'/data' : null;
    }

    public static function migration_target(bool $cleanup=false, ?string $restore=null): ?array {
        if (!$cleanup && !manage()) return null;
        $root = self::root();
        if ($root===null) return null;
        $saved=self::selection();
        $selection=['site'=>basename($root),'release'=>TCRC_CA_BACKEND_RELEASE];
        if (isset($saved['restore']) && $saved['restore'][0]===$restore) $selection['restore']=$saved['restore'];
        if ($saved!==$selection) return null;
        $release = $root.'/releases/'.TCRC_CA_BACKEND_RELEASE;
        if (!self::private_dir($root) || !self::private_dir($release) ||
            (self::json_file($release.'/ready.json')['release']??null)!==TCRC_CA_BACKEND_RELEASE) return null;
        return ['data'=>$root.'/data','release'=>$release,'python'=>$release.'/venv/bin/python'];
    }

    public static function restore_id(): ?string {
        return self::selection()['restore'][0] ?? null;
    }

    public static function research_config(): ?array {
        self::selection();
        return self::config();
    }

    public static function launch_research(array $config, string $operation, float $deadline, array $request, ?string $guest_network = null): array {
        $release = $config['release'];
        $data = dirname($config['storage']);
        $lock = self::lock_file($data.'/provider/owner.lock');
        try {
            if (!is_resource($lock) || !flock($lock, LOCK_EX|LOCK_NB)) return ['error'=>'accounting_busy'];
            if (self::research_config() !== $config) return ['error'=>'selection_changed'];
            $command = [$config['python'], '-I', '-S', '-B', $release.'/knowledge/managed_backend.py',
                'launch-research', $release, $data, TCRC_CA_BACKEND_RELEASE, $operation,
                number_format($deadline, 6, '.', '')];
            if ($guest_network !== null) $command[] = $guest_network;
            return DocumentProcess::run_json($command, $release, $config['temp'], $request, $lock, 4096, 4, 4013024);
        } finally {
            if (is_resource($lock)) fclose($lock);
        }
    }

    private static function python_candidates(): array {
        $paths = [];
        foreach (['/usr/local/bin', '/usr/bin'] as $bin) {
            $versioned = array_filter(glob($bin.'/python3.*') ?: [],
                static fn($path)=>preg_match('~^/[^\x00]+/python3\.[0-9]+$~D',$path));
            usort($versioned, static fn($a,$b)=>strnatcmp($b,$a));
            array_push($paths, $bin.'/python3', $bin.'/python', ...$versioned);
        }
        return $paths;
    }

    private static function inspect_python(?array $install = null): array {
        $unavailable = DocumentProcess::availability();
        if ($unavailable !== null) return ['error' => $unavailable];
        $package = dirname(__DIR__).'/backend';
        $deadline = hrtime(true) + 45_000_000_000;
        $remaining = static fn(): int => (int) floor(($deadline - hrtime(true)) / 1_000_000_000);
        $seen = [];
        $rows = [];
        $failure = 'python_missing';
        foreach (self::python_candidates() as $path) {
            if (!@is_file($path)) continue;
            $resolved = realpath($path) ?: $path;
            if (isset($seen[$resolved])) continue;
            $seen[$resolved] = true;
            $row = ['path' => $path];
            if (!@is_executable($path)) {
                $rows[] = $row + ['error' => 'python_not_executable'];
                $failure = 'python_check_failed';
                continue;
            }
            if ($remaining() < 3) break;
            $command = [$path, '-I', '-S', '-B', $package.'/knowledge/backend_python.py'];
            // Diagnose stages dependencies only in disposable storage.
            $seconds = $install === null ? min(18, $remaining() - 1) : 2;
            if ($install === null) array_push($command, (string) ($seconds - 1), $package);
            $row += self::execute($command, $package, $seconds);
            $error = $row['error'] ?? null;
            if ($error === null && $install === null && ($row['tools'] ?? null) === 'ready') {
                $rows[] = $row;
                return ['diagnostics' => $rows, 'detected_only' => true];
            }
            if ($error === null && $install !== null) {
                if ($remaining() < 6) {
                    $rows[] = $row + ['error' => 'python_check_deadline'];
                    break;
                }
                $seconds = min(29, $remaining());
                $result = self::execute([$path, '-I', '-S', '-B', $package.'/knowledge/managed_backend.py',
                    'setup', $package, $install['root'], TCRC_CA_BACKEND_RELEASE,
                    $install['mode'], $install['zone'], (string) ($seconds - 1)], $package, $seconds);
                if (($result['release'] ?? null) === TCRC_CA_BACKEND_RELEASE) {
                    $rows[] = $row + ['tools' => 'ready'];
                    return $result + ['diagnostics' => $rows];
                }
                $error = $result['error'] ?? 'readiness_failed';
                $row['error'] = $error;
                if (!in_array($error, ['process_unavailable', 'venv_unavailable', 'dependencies_unavailable'], true)) {
                    $rows[] = $row;
                    return ['error' => $error, 'diagnostics' => $rows];
                }
            }
            $rows[] = $row;
            $failure = 'python_check_failed';
        }
        return ['error' => $failure, 'diagnostics' => $rows, 'detected_only' => $install === null];
    }

    private static function selection() {
        clear_draft_option_cache(self::OPTION);
        return get_option(self::OPTION, null);
    }

    private static function selection_revision($saved): string {
        return hash('sha256', serialize([TCRC_CA_BACKEND_RELEASE, $saved]));
    }

    // The detached worker inherits this open file description. Close the
    // stream without unlocking it while another process may still own it.
    private static function lock_file(string $path, bool $create = false) {
        $parent = dirname($path);
        if (!self::private_dir($parent) || is_link($path)) return false;
        $stream = false;
        if ($create && !file_exists($path)) {
            $mask = umask(0077);
            try { $stream = @fopen($path, 'x+b'); }
            finally { umask($mask); }
        }
        $stream = $stream ?: @fopen($path, 'rb');
        if (!is_resource($stream)) return false;
        clearstatcache(true, $path);
        $file = @lstat($path);
        $handle = fstat($stream);
        if (!$file || !$handle || ($file['mode'] & 0177777) !== 0100600 ||
            $file['uid'] !== fileowner($parent) || $file['nlink'] !== 1 ||
            $file['ino'] !== $handle['ino'] || $file['dev'] !== $handle['dev']) {
            fclose($stream);
            return false;
        }
        return $stream;
    }

    private static function readiness(): array {
        $config = self::config();
        if ($config === null) return ['error'=>'installed_release_mismatch'];
        $result = self::operation($config, 'check');
        if (($result['release'] ?? null) === TCRC_CA_BACKEND_RELEASE) self::rearm_worker($config);
        return $result;
    }

    private static function rearm_worker(array $config): void {
        $fence=self::document_fence();
        if (!is_resource($fence)) return;
        try {
            if (self::config()===$config && !wp_next_scheduled(self::WORK) &&
                (self::operation($config, 'work-pending', $fence)['pending'] ?? false) === true) self::queue_worker();
        } finally { fclose($fence); }
    }

    private static function provision($saved): array {
        if (isset($saved['removal'])) return ['error'=>'selection_changed'];
        $root = self::root();
        if ($root === null) return ['error'=>'unsupported_storage_layout'];
        if ($saved !== null &&
            (!in_array($saved['release'] ?? '', self::PREDECESSORS, true) || ($saved['site'] ?? null) !== basename($root)))
            return ['error'=>'installed_release_mismatch'];
        if ($saved !== null &&
            (!self::private_file($root.'/data/provider/live.sqlite') || !self::private_file($root.'/data/provider/owner.lock')))
            return ['error'=>'established_installation_missing'];
        $zone = wp_timezone_string();
        if ($saved !== null || $zone === '+00:00' || $zone === '-00:00') $zone = 'UTC';
        if (str_starts_with($zone, '+') || str_starts_with($zone, '-')) return ['error'=>'timezone_required'];
        if ($saved !== null) {
            $lock = self::setup_lock($root);
            if ($lock === null) return ['error'=>'setup_busy'];
            try {
                if (self::selection() !== $saved) return ['error'=>'selection_changed'];
                if (self::migration_pending($root)) return ['error'=>'migration_pending'];
                $paused = self::pause_with_runtime($root, $saved['release'], get_current_user_id(), $lock);
                if (($paused['saved'] ?? false) !== true) return $paused;
            } finally {
                fclose($lock);
            }
        }
        $result = self::inspect_python(['root'=>$root, 'mode'=>$saved === null ? 'fresh' : 'retain', 'zone'=>$zone]);
        if (($result['release'] ?? null) !== TCRC_CA_BACKEND_RELEASE) return $result;
        $switched = self::switch_release($root, $saved, TCRC_CA_BACKEND_RELEASE);
        if (isset($switched['error'])) return $switched;
        if ($config = self::config()) self::rearm_worker($config);
        return $result + ['update_paused' => $saved !== null];
    }

    private static function recovery_release(string $root): ?string {
        $organization = get_option(Organization::OPTION,null);
        $scope = get_option(ScopePolicy::OPTION,null);
        $legacy = in_array($organization['schema_version']??null,[1,2],true) && ($scope['schema_version']??null)===1;
        $canonical = Organization::valid($organization) && ScopePolicy::valid($scope,$organization)
            && $organization['collections']!==[];
        foreach (self::RECOVERY as $release=>$label) {
            if (in_array($release,[self::AURORA_LITE_095_ACCEPTED,self::AURORA_LITE_095_GUEST,self::AURORA_LITE_095_SIGNED_IN,self::AURORA_LITE_094_FINAL,self::AURORA_LITE_094_INSPECTION,self::AURORA_OPERATOR_STARTUP,self::AURORA_WIZARD,self::AURORA_SPENDING,self::AURORA_WORKSPACE,...self::AURORA_PUBLICATION_INTEGRITY,self::AURORA_OPENAI_ONLY,self::AURORA_DATE_ONLY,self::AURORA_EXCERPTS,self::AURORA_PUBLISHED,self::AURORA_ADMIN_ONLY],true) ? !($legacy || $canonical) : !$legacy) continue;
            $marker=$root.'/releases/'.$release.'/ready.json';
            if (self::private_file($marker) && (self::json_file($marker)['release']??null)===$release)
                return $release;
        }
        return null;
    }

    private static function prepare_rollback($saved): array {
        $root = self::root();
        if ($root === null) return ['error'=>'unsupported_storage_layout'];
        $release=self::recovery_release($root);
        if ($release===null || $saved !== ['site'=>basename($root), 'release'=>TCRC_CA_BACKEND_RELEASE])
            return ['error'=>'previous_unavailable'];
        $result = self::switch_release($root,$saved,$release);
        return isset($result['error']) ? $result : ['rollback_prepared'=>self::RECOVERY[$release]];
    }

    public static function migration_release_lock(array $target) {
        return self::setup_lock(dirname($target['data']));
    }

    public static function migration_source_locks(array $target): array {
        $locks=[];
        try {
            foreach (['provider/owner.lock','documents/.worker.lock','documents/.state.lock'] as $name) {
                $lock=self::lock_file($target['data'].'/'.$name,$name!=='provider/owner.lock');
                if (!is_resource($lock)) throw new \RuntimeException('Source workspace fence unavailable.');
                $locks[]=$lock;
                if (!flock($lock,LOCK_EX|LOCK_NB)) throw new \RuntimeException('Source workspace is busy.');
            }
            if (self::migration_target()!==$target) throw new \RuntimeException('Source release selection changed.');
            return $locks;
        } catch (\Throwable $error) {
            foreach ($locks as $lock) fclose($lock);
            throw $error;
        }
    }

    public static function remove_published_document(string $job, string $collection, ?string $snapshot): array {
        $target=self::migration_target();
        self::require_removal($target!==null, 'The matched backend is unavailable.');
        return MigrationAdmin::with_document_removal($target,static function(callable $discard) use ($target,$job,$collection,$snapshot) {
            $setup=self::migration_release_lock($target);
            self::require_removal(is_resource($setup),'The workspace is busy. Retry deletion after it is idle.');
            $locks=[];
            try {
                self::require_removal(self::migration_target()===$target,'The selected backend changed.');
                self::check_removal_quiescence(dirname($target['data']),$locks,false);
                $request=['collection'=>$collection,'snapshot'=>$snapshot,'confirm'=>true,'finish'=>false];
                $suffix='/'.$job.'/delete-draft';
                $prepared=DocumentProcess::invoke('POST',$suffix,$request,null,$setup);
                self::require_removal(($prepared['data']['pending']??null)===$job,
                    'Deletion could not start. Check that the published document and storage are current.');
                $discard();
                ProblemReports::erase_document_payloads('R-'.$job);
                $request['finish']=true;
                $done=DocumentProcess::invoke('POST',$suffix,$request,null,$setup);
                self::require_removal(($done['data']['deleted']??null)===true,
                    'Deletion is incomplete. Check private storage and use Retry document deletion.');
                return $done['data'];
            } finally {
                foreach ($locks as $lock) fclose($lock);
                fclose($setup);
            }
        });
    }

    public static function apply_document_correction(string $job, array $request): ?array {
        $target=self::migration_target();
        self::require_removal($target!==null,'The matched backend is unavailable.');
        $setup=self::migration_release_lock($target);
        self::require_removal(is_resource($setup),'The workspace is busy.');
        $locks=[];
        try {
            self::require_removal(self::migration_target()===$target,'The selected backend changed.');
            self::check_removal_quiescence(dirname($target['data']),$locks,false);
            return DocumentProcess::invoke('POST','/'.$job.'/publish',$request,null,$setup);
        } finally {
            foreach ($locks as $lock) fclose($lock);
            fclose($setup);
        }
    }

    public static function document_fence() {
        $root=self::root();
        $fence=$root===null ? null : self::setup_lock($root,LOCK_SH);
        if (is_resource($fence)) self::selection();
        return $fence;
    }

    private static function setup_lock(string $root, int $mode=LOCK_EX) {
        $lock=self::lock_file($root.'/.setup.lock');
        if (!is_resource($lock)) return null;
        if (flock($lock,$mode|LOCK_NB)) return $lock;
        fclose($lock);
        return null;
    }

    private static function switch_release(string $root,$saved,string $target): array {
        $lock=self::setup_lock($root);
        if ($lock===null) return ['error'=>'setup_busy'];
        try { return self::switch_locked($root,$saved,$target); }
        finally { fclose($lock); }
    }

    private static function switch_locked(string $root, $saved, string $target): array {
        $release = $root.'/releases/'.$target;
        $marker = $release.'/ready.json';
        if (!self::private_dir($release) || !self::private_file($marker) ||
            (self::json_file($marker)['release'] ?? null) !== $target)
            return ['error'=>$target === self::STAGING_3 ? 'previous_unavailable' : 'readiness_failed'];
        $data = $root.'/data';
        $accounting = self::lock_file($data.'/provider/owner.lock');
        if ($accounting === false) return ['error'=>'established_installation_missing'];
        try {
            if (!flock($accounting, LOCK_EX|LOCK_NB)) return ['error'=>'accounting_busy'];
            $worker = self::lock_file($data.'/documents/.worker.lock', true);
            if ($worker === false) return ['error'=>'private_storage_unavailable'];
            try {
                if (!flock($worker, LOCK_EX|LOCK_NB)) return ['error'=>'document_worker_busy'];
                if (self::selection() !== $saved) return ['error'=>'selection_changed'];
                if (self::migration_pending($root)) return ['error'=>'migration_pending'];
                if ($target!==TCRC_CA_BACKEND_RELEASE &&
                    isset(get_option(SiteMigration::SUMMARY,[])['historical_ledger'])) return ['error'=>'migration_forward_recovery'];
                // The ZIP supplies the verifier. Only the target runtime and
                // the current persistent data need to be available.
                $tool = dirname(__DIR__).'/backend/knowledge/managed_backend.py';
                $reads_linked = in_array($target,[TCRC_CA_BACKEND_RELEASE,self::AURORA_LITE_095_ACCEPTED,self::AURORA_LITE_095_GUEST,self::AURORA_LITE_095_SIGNED_IN,self::AURORA_LITE_094_FINAL,self::AURORA_LITE_094_INSPECTION,self::AURORA_OPERATOR_STARTUP,self::AURORA_WIZARD,self::AURORA_SPENDING,self::AURORA_WORKSPACE],true) || in_array($target,self::AURORA_PUBLICATION_INTEGRITY,true);
                // A matched forward update may verify the library while deletion still awaits Retry.
                $result = self::execute([$release.'/venv/bin/python','-I','-S','-B',$tool,$reads_linked?'check-cloud-only-update':'check-legacy-recovery',
                    $release,$data,$target,...($target===TCRC_CA_BACKEND_RELEASE?['allow-published-deletion']:[]),
                    ...(in_array($target,[TCRC_CA_BACKEND_RELEASE,self::AURORA_LITE_095_ACCEPTED,self::AURORA_LITE_095_GUEST,self::AURORA_LITE_095_SIGNED_IN,self::AURORA_LITE_094_FINAL,self::AURORA_LITE_094_INSPECTION,self::AURORA_OPERATOR_STARTUP,self::AURORA_WIZARD,self::AURORA_SPENDING],true)?[]:['prior-query-policy'])], $release, 10, $data.'/tmp');
                if (($result['release'] ?? null) !== $target) return $result;
                if ($target===TCRC_CA_BACKEND_RELEASE) {
                    foreach ([Organization::OPTION,ScopePolicy::OPTION,ResearchDate::OPTION,PublishedResearch::INDEXED_OPTION] as $option) clear_draft_option_cache($option);
                    $library=library_id(scope_policy());
                    if ($library===null || array_diff($result['library_collections']??[],[$library]))
                        return ['error'=>'library_review_required'];
                    if (Organization::retired_rules(get_option(Organization::OPTION,null)))
                        return ['error'=>'retired_research_rules'];
                    if (!ResearchDate::valid(get_option(ResearchDate::OPTION,null)))
                        return ['error'=>'retired_applicability'];
                    if (PublishedResearch::retired_indexed_settings(get_option(PublishedResearch::INDEXED_OPTION,null)))
                        return ['error'=>'retired_indexed_settings'];
                }
                $status = persist_draft_option(self::OPTION, $saved, ['site'=>basename($root), 'release'=>$target]);
                return $status === 'saved' ? $result : ['error'=>'selection_changed'];
            } finally {
                fclose($worker);
            }
        } finally {
            fclose($accounting);
        }
    }

    private static function request_action(string $action, $revision, bool $guided): array {
        if ($action === 'diagnose') return $guided ? ['error'=>'selection_changed'] : self::inspect_python();
        $saved = self::selection();
        if (!is_string($revision) || !hash_equals(self::selection_revision($saved), $revision))
            return ['error'=>'selection_changed'];
        if ($guided && ($action!=='setup' || $saved!==null || !SetupWizard::mark_started()))
            return ['error'=>'selection_changed'];
        return match ($action) {
            'readiness' => self::readiness(),
            'setup' => self::provision($saved),
            'rollback' => self::prepare_rollback($saved),
            default => ['error'=>'selection_changed'],
        };
    }

    public static function handle(): void {
        if (!self::site() || wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')
            wp_die('Access denied.', '', ['response' => 403]);
        check_admin_referer(self::ACTION);
        $action = wp_unslash($_POST['backend_action'] ?? null);
        $saved = self::selection();
        if ($action === 'remove') self::handle_removal($saved);
        if (!manage() || isset($saved['removal']) || isset($saved['restore'])) wp_die('Access denied.', '', ['response'=>403]);
        $guided=SetupWizard::posted('hosting');
        $result = self::request_action(is_string($action) ? $action : '', wp_unslash($_POST['selection_revision'] ?? null), $guided);
        set_transient(self::ACTION.'_'.get_current_user_id(), $result, 300);
        wp_safe_redirect(SetupWizard::return_to('hosting',maintenance_url('backend')), 303);
        exit;
    }

    public static function queue_worker(bool $start = false): void {
        if (!wp_next_scheduled(self::WORK)) wp_schedule_single_event(time(), self::WORK);
        if ($start) self::dispatch_worker('upload');
    }

    public static function work(): void {
        self::dispatch_worker('scheduled');
    }

    private static function dispatch_worker(string $source): void {
        $result = self::launch_worker();
        $busy = ($result['error'] ?? null) === 'document_worker_busy';
        $started = ($result['started'] ?? false) === true;
        $state = $busy ? 'Document worker busy' : match (true) {
            $started => 'Worker launch requested',
            isset($result['error']) => 'Backend or worker unavailable',
            default => 'No pending document work',
        };
        set_transient(self::WORK.'_'.$source, ['time'=>time(),'state'=>$state], DAY_IN_SECONDS);
        if (($started || $busy) && !wp_next_scheduled(self::WORK))
            wp_schedule_single_event(time() + 60, self::WORK);
    }

    private static function launch_worker(): array {
        $fence=self::document_fence();
        if (!is_resource($fence)) return ['error'=>'setup_busy'];
        try { return self::start_document_worker(); }
        finally { fclose($fence); }
    }

    private static function start_document_worker(): array {
        $root = self::root();
        if ($root === null || self::config() === null) return ['error'=>'backend_unavailable'];
        $lock = self::lock_file($root.'/data/documents/.worker.lock', true);
        if ($lock === false) return ['error'=>'backend_unavailable'];
        try {
            if (!flock($lock, LOCK_EX|LOCK_NB)) return ['error'=>'document_worker_busy'];
            self::selection();
            $config = self::config();
            return $config === null ? ['error'=>'backend_unavailable'] : self::operation($config, 'start-worker', $lock);
        } finally {
            fclose($lock);
        }
    }

    public static function process_upload(): void {
        if (!DocumentIntakeAdmin::allowed() || wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')
            wp_die('Access denied.', '', ['response' => 403]);
        check_admin_referer(self::WORK);
        self::dispatch_worker('manual');
        $job=wp_unslash($_POST['job']??null);
        wp_safe_redirect(DocumentIntakeAdmin::url(DocumentIntakeAdmin::index_location($job)),303);
        exit;
    }

    public static function render_worker(array $location): void {
        if (!self::site()) return;
        echo '<form method="post" action="'.esc_url(SetupWizard::post_url('documents')).'">';
        echo '<input type="hidden" name="action" value="'.esc_attr(self::WORK).'">';
        wp_nonce_field(self::WORK);
        if (isset($location['job'])) echo '<input type="hidden" name="job" value="'.esc_attr($location['job']).'">';
        submit_button('Start queued work', 'secondary', 'submit', false);
        echo '</form><details><summary>Processing schedule ';
        settings_help('document-worker-schedule', 'Processing schedule');
        echo '</summary>';
        $next = wp_next_scheduled(self::WORK);
        echo '<p>'.esc_html($next ? 'Next scheduled check · '.wp_date('Y-m-d H:i:s', $next) : 'No check scheduled').'</p>';
        if (defined('DISABLE_WP_CRON') && DISABLE_WP_CRON)
            echo '<p>WordPress traffic-driven scheduling is disabled by the site configuration.</p>';
        foreach (['upload'=>'Automatic upload launch','scheduled'=>'Scheduled callback','manual'=>'Manual launch'] as $source=>$label) {
            $recent = get_transient(self::WORK.'_'.$source);
            if (is_array($recent)) echo '<p>'.esc_html($label.' · '.wp_date('Y-m-d H:i:s',$recent['time']).' · '.$recent['state']).'</p>';
        }
        echo '</details>';
    }

    private static function message(string $code): string {
        return match ($code) {
            'unsupported_storage_layout' => 'Use AURORA_REFERENCE_PRIVATE_PARENT in wp-config.php to configure a short, writable, mode-0700 directory outside the web roots.',
            'private_storage_unavailable' => 'WordPress could not verify the private backend directory or its permissions.',
            'php_process_unavailable' => 'Web PHP does not allow the required process functions.',
            'python_probe_temp_unavailable' => 'Web PHP or Python could not use private temporary storage.',
            'python_missing' => 'Web PHP found no Python executable in the trusted system paths.',
            'python_not_executable' => 'Web PHP found the file but could not execute it.',
            'process_unavailable' => 'The interpreter did not return a usable response to web PHP.',
            'python_check_failed' => 'No usable Python interpreter was confirmed. See the checks below.',
            'python_check_deadline' => 'The compatibility check ran out of time.',
            'unsupported_python_version' => 'This package requires a final CPython release in the 3.12, 3.13 or 3.14 series.',
            'unsupported_python_platform' => 'The bundled native dependencies require Linux x86-64 with glibc 2.28 or newer.',
            'venv_unavailable' => 'Python could not create a virtual environment.',
            'migration_pending' => 'Finish the pending private import before switching application releases.',
            'retired_provider_assignment' => 'The predecessor uses a retired answer model. Assign an approved OpenAI model in the previous matched release and retry.',
            'retired_indexed_settings' => 'The predecessor uses a retired embedding, reranking or selector model. Review the saved OpenAI research settings in the previous matched release and retry.',
            'retired_research_rules' => 'Saved research rules prevent this update. Review and remove the saved entries in the previous matched release before continuing.',
            'query_policy_forward_recovery' => 'The retained backend cannot apply the installation-wide query policy. Keep the current backend selected.',
            'library_review_required' => 'The predecessor library requires review. Keep its matched release and preserve its source restrictions, drafts and publication history before attempting conversion.',
            'retired_applicability' => 'Saved research categories or active publication restrictions prevent this update. Review them in the previous matched release before continuing.',
            'migration_forward_recovery' => 'Preserve the imported history and accounting controls with a compatible forward release.',
            'previous_unavailable' => 'The previous matched release is unavailable for recovery.',
            'document_worker_busy' => 'Document processing is still running. Wait for it to finish, then retry backend setup.',
            'migration_ledger_not_empty', 'migration_provider_not_empty' => 'The destination contains existing provider or accounting state.',
            'migration_documents_not_empty' => 'The destination contains documents, publications or indexes.',
            'migration_temporary_state_present' => 'The destination contains active or retained temporary state.',
            'migration_wordpress_not_empty' => 'Check for existing assistant reports, history, usage or provider setup.',
            'accounting_busy' => 'Accounting is in use. Wait for active work to finish, then retry backend setup.',
            'accounting_outstanding' => 'Research is paused. Outstanding accounting work must finish before the backend can switch. Retry backend setup after it settles.',
            'accounting_reconciliation_required' => 'Research is paused. An unresolved provider obligation needs accounting reconciliation before the backend can switch. Retry backend setup after reconciliation.',
            'accounting_fault' => 'Research is paused. Resolve the recorded accounting fault, then retry backend setup.',
            'accounting_not_paused' => 'Accounting is still enabled. Retry backend setup to pause research before switching.',
            'accounting_schema', 'accounting_unavailable' => 'The retained accounting ledger could not be verified. Review its status before retrying backend setup.',
            'publication_schema_unsupported' => 'The recovery release cannot read the retained publication format. Keep the current backend selected.',
            'publication_pending' => 'Finish the interrupted publication before changing the selected backend.',
            'publication_integrity' => 'The retained publication history could not be verified. Preserve the existing private workspace for recovery.',
            'package_integrity', 'chunker_mismatch' => 'Backend files do not match the release manifest. Verify and replace the uploaded ZIP, then retry backend setup.',
            'dependencies_mismatch', 'environment_mismatch' => 'The backend Python environment does not match its release. Verify the retained runtime before retrying backend setup.',
            'dependency_install_failed' => 'The bundled dependencies could not be staged in the private environment.',
            'dependencies_unavailable' => 'Python could not load the installed dependencies.',
            'established_installation_missing', 'accounting_missing' => 'Established backend or accounting files are missing. Restore the current data before continuing.',
            'installed_release_mismatch', 'release_mismatch' => 'The saved backend and this plugin release do not match.',
            'timezone_required' => 'Choose a named time zone in Settings → General, then try setup again.',
            'selection_changed' => 'The selected release changed. Reload Backend setup and choose the intended action.',
            'setup_busy' => 'Backend setup is already running. Check again shortly.',
            default => 'Backend readiness could not be confirmed on this host.',
        };
    }

    private static function render_diagnostics(array $rows): void {
        if (!$rows) return;
        echo '<h3>Python detected by web PHP</h3><p>'.esc_html('PHP '.PHP_VERSION.' · '.PHP_SAPI).'</p><ul>';
        foreach ($rows as $row) {
            $label = $row['path'];
            if (isset($row['executable']) && $row['executable'] !== $row['path']) $label .= ' → '.$row['executable'];
            if (isset($row['python'])) {
                $label .= ' · '.$row['implementation'].' '.$row['python'].' · '.$row['system'].' '.$row['platform'];
                if (!empty($row['glibc'])) $label .= ' · glibc '.$row['glibc'];
            }
            $state = isset($row['error']) ? self::message($row['error']) : 'Virtual environment and pip ready.';
            echo '<li><code>'.esc_html($label).'</code> '.esc_html($state).'</li>';
        }
        echo '</ul>';
    }

    public static function fresh_install(): bool {
        return self::selection()===null;
    }

    private static function render_setup_form($saved, bool $guided=false): void {
        echo '<form method="post" action="'.esc_url(SetupWizard::post_url('hosting')).'">';
        echo '<input type="hidden" name="action" value="'.esc_attr(self::ACTION).'">';
        wp_nonce_field(self::ACTION);
        echo '<p class="submit">';
        $revision = self::selection_revision($saved);
        $forward = $saved === null || in_array($saved['release'] ?? '', self::PREDECESSORS, true);
        $label = $guided ? 'Check hosting and set up' : ($saved === null ? 'Set up private backend' : ($forward ? 'Complete backend setup' : 'Check readiness'));
        echo '<input type="hidden" name="selection_revision" value="'.esc_attr($revision).'">';
        echo '<button type="submit" class="button button-primary" name="backend_action" value="'.
            ($forward ? 'setup' : 'readiness').'">'.esc_html($label).'</button>';
        if (!$guided) {
            settings_help('backend-operation', $label);
            echo ' <button type="submit" class="button" name="backend_action" value="diagnose">Check Python compatibility</button>';
            settings_help('backend-python', 'Check Python compatibility');
        }
        echo '</p></form>';
    }

    public static function render_hosting_setup(): void {
        $matched=self::config()!==null;
        $https=is_ssl();
        $wordpress=!is_multisite() && version_compare(get_bloginfo('version'),'6.5','>=');
        $php=PHP_VERSION_ID>=80200;
        $storage=self::root()!==null;
        $process=self::site() && DocumentProcess::availability()===null;
        $rows=[
            'WordPress'=>[$wordpress,'Single-site WordPress 6.5 or later is required.'],
            'HTTPS'=>[$https,'Open WordPress administration over HTTPS.'],
            'PHP'=>[$php,'PHP 8.2 or later is required.'],
            'Server processes'=>[$process,'Web PHP must allow Aurora to launch its local worker.'],
            'Private document storage'=>[$storage,self::message('unsupported_storage_layout')],
            'Python and bundled dependencies'=>[$matched,$matched?'Verified during setup.':'Checked during setup.'],
        ];
        echo '<dl class="aurora-hosting-checks">';
        foreach ($rows as $label=>[$ok,$detail]) {
            echo '<div><dt>'.esc_html($label).'</dt><dd>';
            echo $ok?'<strong class="aurora-setup-verified">Verified</strong>':esc_html($detail);
            echo '</dd></div>';
        }
        echo '</dl>';
        if ($matched) {
            echo '<p>The private workspace is ready. Aurora will check document processing when you add a document.</p>';
            return;
        }
        if (!self::fresh_install()) {
            echo '<p>This installation already has a backend. <a href="'.esc_url(maintenance_url('backend')).
                '">Review its update or recovery</a> to keep existing documents and accounting.</p>';
            return;
        }
        if (!$wordpress || !$https || !$php || !$storage || !$process) return;
        $result=get_transient(self::ACTION.'_'.get_current_user_id());
        if (isset($result['error'])) {
            echo '<div class="notice notice-error"><p>'.esc_html(self::message($result['error'])).'</p>';
            $reasons=array_unique(array_column($result['diagnostics']??[],'error'));
            foreach ($reasons as $reason) if ($reason!==$result['error'])
                echo '<p>'.esc_html(self::message($reason)).'</p>';
            echo '</div>';
        }
        self::render_setup_form(null,true);
    }

    public static function render(): void {
        $saved = self::selection();
        if (isset($saved['removal'])) {
            echo '<section class="tcrc-dash-panel"><h2>Backend setup</h2>';
            self::render_removal($saved);
            echo '</section>';
            return;
        }
        $config = self::config();
        $result = get_transient(self::ACTION.'_'.get_current_user_id());
        $ready = $config !== null && (empty($result['error']) || !empty($result['detected_only']));
        echo '<section class="tcrc-dash-panel"><h2>Backend setup '; settings_help('backend-setup','Backend setup'); echo '</h2>';
        if (!empty($result['error'])) {
            $message = self::message($result['error']);
            echo '<div class="notice notice-error"><p>'.esc_html($message).'</p></div>';
        }
        if (is_string($result['rollback_prepared']??null))
            echo '<div class="notice notice-success"><p>Previous backend selected. Upload the matching '.
                esc_html($result['rollback_prepared']).' plugin ZIP to complete recovery.</p></div>';
        if ($ready && ($result['release'] ?? null) === TCRC_CA_BACKEND_RELEASE) {
            echo '<div class="notice notice-success"><p><strong>Backend setup successful — Ready</strong></p>';
            if (!empty($result['update_paused']))
                echo '<p>Research remains paused. Enable it in Provider settings when ready.</p>';
            echo '</div>';
        }
        $details = $ready ? self::json_file($config['release'].'/ready.json') : [];
        echo '<dl><dt>Python environment</dt><dd>'.esc_html($details['python'] ?? 'Pending').'</dd>';
        echo '<dt>Required dependencies</dt><dd>'.($ready ? 'Installed' : 'Pending').'</dd>';
        echo '<dt>Plugin and backend release ';
        settings_help('backend-readiness', 'Backend readiness');
        echo '</dt><dd>'.($ready ? 'Matched' : 'Pending').'</dd>';
        echo '<dt>Private storage</dt><dd>'.($ready ? 'Ready' : 'Pending').'</dd>';
        echo '<dt>Accounting database</dt><dd>'.($ready ? 'Ready · schema '.(int)$details['ledger_schema'] : 'Pending').'</dd>';
        echo '</dl><p><a href="'.esc_url(dashboard_url('providers')).'">Provider and research status</a></p>';
        if ($ready) {
            echo '<details><summary>Backend details</summary><ul><li>'.esc_html('SQLite '.$details['sqlite'].' · Linux '.$details['platform']).'</li>';
            foreach ($details['dependencies'] as $name => $version) echo '<li>'.esc_html($name.' '.$version).'</li>';
            echo '</ul></details>';
        }
        self::render_diagnostics($result['diagnostics'] ?? []);
        $saved=self::selection();
        self::render_setup_form($saved);
        $revision=self::selection_revision($saved);
        $root = self::root();
        $previous=$root===null?null:self::recovery_release($root);
        if ($previous!==null && $saved === ['site'=>basename($root), 'release'=>TCRC_CA_BACKEND_RELEASE] &&
            !isset(get_option(SiteMigration::SUMMARY,[])['historical_ledger'])) {
            $label=self::RECOVERY[$previous];
            echo '<details><summary>Recover previous release ';
            settings_help('backend-recovery', 'Recover previous release');
            echo '</summary><p>Have the matching '.esc_html($label).
                ' ZIP available before selecting its private backend. Document access pauses until the matching plugin is installed.</p>';
            echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">';
            echo '<input type="hidden" name="action" value="'.esc_attr(self::ACTION).'">';
            wp_nonce_field(self::ACTION);
            echo '<input type="hidden" name="selection_revision" value="'.esc_attr($revision).'">';
            echo '<button class="button" type="submit" name="backend_action" value="rollback">Prepare '.esc_html($label).' recovery</button></form></details>';
        }
        self::render_removal($saved);
        echo '</section>';
    }
}

add_action('admin_post_'.BackendSetup::ACTION, [BackendSetup::class, 'handle']);
add_action(BackendSetup::WORK, [BackendSetup::class, 'work']);
add_action('admin_post_'.BackendSetup::WORK, [BackendSetup::class, 'process_upload']);
