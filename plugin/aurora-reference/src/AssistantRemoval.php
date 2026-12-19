<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

final class RemovalNotice extends \RuntimeException {
    public const ACCOUNTING_GUIDANCE = 'Review outstanding charges under Usage → Recorded usage. For interrupted requests, use Recover interrupted accounting under Settings → OpenAI connection.';

    public function __construct(string $message, public readonly string $reason = 'correction_busy') {
        parent::__construct($message);
    }
}

/** Permanent removal uses the existing managed backend selection and locks. */
trait AssistantRemoval {
    private const REMOVE_CONFIRMATION = 'REMOVE ASSISTANT DATA';

    private static function require_removal(bool $condition, string $message): void {
        if (!$condition) throw new RemovalNotice($message);
    }

    private static function render_removal($saved): void {
        ?>
        <details open>
            <summary>Permanently remove assistant data</summary>
            <p>Pause research and finish outstanding work first. This permanently deletes this site's assistant
                settings, credentials, documents, indexes, usage history and private backend.
                Deactivation, updates and ordinary plugin deletion keep that data.</p>
            <p>WordPress site <strong><?php echo esc_html(site_url()); ?></strong></p>
            <form method="post" action="<?php echo esc_url(admin_url('admin-post.php')); ?>">
                <input type="hidden" name="action" value="<?php echo esc_attr(self::ACTION); ?>">
                <input type="hidden" name="selection_revision" value="<?php echo esc_attr(self::selection_revision($saved)); ?>">
                <?php wp_nonce_field(self::ACTION); ?>
                <label>Type REMOVE ASSISTANT DATA
                    <input type="text" name="remove_confirmation" autocomplete="off" required>
                </label>
                <button type="submit" class="button" name="backend_action" value="remove">Permanently remove assistant data</button>
            </form>
        </details>
        <?php
    }

    public static function can_retry_removal(): bool {
        return self::site() && current_user_can('manage_options') &&
            in_array(Policy::ADMIN, wp_get_current_user()->roles, true) &&
            isset(self::selection()['removal']);
    }

    public static function render_removal_retry(): void {
        if (!self::can_retry_removal()) wp_die('Access denied.', '', ['response'=>403]);
        echo '<div class="wrap"><h1>Maintenance</h1>';
        self::render_removal(self::selection());
        echo '</div>';
    }

    private static function handle_removal($saved): void {
        if (!manage() && !self::can_retry_removal()) wp_die('Access denied.', '', ['response'=>403]);
        $revision = wp_unslash($_POST['selection_revision'] ?? null);
        if (!is_string($revision) || !hash_equals(self::selection_revision($saved), $revision) ||
            wp_unslash($_POST['remove_confirmation'] ?? null) !== self::REMOVE_CONFIRMATION) {
            wp_die('Reload Backend & updates and type REMOVE ASSISTANT DATA to confirm.', '', ['response'=>409, 'back_link'=>true]);
        }
        try {
            self::remove_assistant($saved);
        } catch (\Throwable $error) {
            $reason = $error instanceof RemovalNotice ? $error->getMessage() : 'The cleanup could not be verified.';
            $message = '<p>'.esc_html($reason.' Leave the plugin installed until cleanup succeeds.').'</p>';
            $current = self::selection();
            if (isset($current['removal'])) {
                ob_start();
                self::render_removal($current);
                $message .= ob_get_clean();
            } else {
                $message .= '<p><a href="'.esc_url(maintenance_url('backend')).'">Return to Backend &amp; updates</a></p>';
            }
            wp_die($message, 'Assistant data removal incomplete', ['response'=>409]);
        }
        wp_die('<p>Assistant data was removed from this site. Open WordPress Plugins, deactivate this plugin, then choose Delete.</p>'.
            '<p><a href="'.esc_url(admin_url('plugins.php')).'">Open Plugins</a></p>',
            'Assistant data removed', ['response'=>200]);
    }

    private static function remove_assistant($saved): void {
        self::require_removal(!isset($saved['restore']), 'Finish the pending backup restore first.');
        self::require_removal(!defined('CUSTOM_USER_TABLE') && !defined('CUSTOM_USER_META_TABLE'),
            'The site uses custom WordPress user tables. Ask the operator to verify user data ownership.');
        $root = self::root();
        self::require_removal($root !== null, 'The private storage location could not be verified.');
        clearstatcache(true, $root);
        $rootExists = file_exists($root) || is_link($root);
        $resuming = isset($saved['removal']);
        $locks = [];
        try {
            if ($rootExists) {
                $entry = @lstat($root);
                self::require_removal(self::private_dir($root) && $entry &&
                    $entry['uid'] === fileowner(dirname($root)) &&
                    ($saved['site'] ?? null) === basename($root), 'The selected backend does not own this private workspace.');
                $identity = [$root, $entry['dev'], $entry['ino']];
                if ($resuming) {
                    self::require_removal($saved['removal'] === $identity, 'The private workspace changed during removal.');
                } else {
                    $locks[] = self::removal_lock($root.'/.migration-transfer.lock', true);
                }
                $locks[] = self::removal_lock($root.'/.setup.lock', $resuming);
                clearstatcache(true, $root);
                $lockedRoot = @lstat($root);
                self::require_removal($lockedRoot && self::private_dir($root) &&
                    [$root, $lockedRoot['dev'], $lockedRoot['ino']] === $identity,
                    'The private workspace changed while acquiring its locks.');
                self::require_removal(self::selection() === $saved, 'The backend selection changed. Reload and try again.');
                $python = self::removal_python($identity);
                if (!$resuming) {
                    self::check_removal_quiescence($root, $locks);
                    // Keep ownership and the removal fence in the existing selection until readback completes.
                    $next = $saved + ['removal'=>$identity];
                    self::require_removal(persist_draft_option(self::OPTION, $saved, $next) === 'saved',
                        'Could not save the verified removal selection.');
                    $saved = $next;
                }
                $result = self::workspace_operation($python, 'remove-workspace', $identity, $locks);
                self::require_workspace_result($result, 'removed');
                clearstatcache(true, $root);
                self::require_removal(!file_exists($root) && !is_link($root), 'Could not verify private workspace removal.');
            } else {
                self::require_removal($saved === null ||
                    ($resuming && ($saved['site'] ?? null) === basename($root) &&
                        ($saved['removal'][0] ?? null) === $root),
                    'The selected private workspace is missing. Check the backend before removing data.');
            }
            self::require_removal(self::selection() === $saved, 'The backend selection changed. Reload and try again.');
            self::remove_wordpress_data();
            self::remove_option(self::OPTION, 'Could not clear the backend selection.');
        } finally {
            foreach ($locks as $lock) fclose($lock);
        }
    }

    // The caller holds the existing transfer lock. The matched release and
    // incoming ZIP live outside the data being replaced.
    public static function reset_for_restore(array $target, string $id, string $bundle, string $manifest, string $baseline, int $deadline, callable $prepared): void {
        $root=dirname($target['data']);
        $saved=self::selection();
        $setup=self::migration_release_lock($target);
        check_migration(is_resource($setup),'The backend is busy. Try the restore again.');
        $locks=[$setup];
        try {
            check_migration(self::migration_target(false,$id)===$target && self::selection()===$saved,
                'The destination changed. Review the backup again.');
            SiteMigration::check_destination_database();
            $entry=lstat($root);
            check_migration($entry!==false,'The private workspace could not be verified.');
            $identity=[$root,$entry['dev'],$entry['ino']];
            $marker=[$id,$identity];
            $python=self::removal_python($identity);
            $zone=wp_timezone_string();
            if (in_array($zone,['+00:00','-00:00'],true)) $zone='UTC';
            check_migration(!str_starts_with($zone,'+') && !str_starts_with($zone,'-'),
                'Select a named timezone in WordPress General settings before restoring.');
            if (isset($saved['restore'])) {
                check_migration($saved['restore']===$marker,'The private workspace changed during restore.');
            } else {
                self::check_removal_quiescence($root,$locks);
                check_migration(hash_equals($baseline,migration_ledger_digest($target['data'].'/provider/live.sqlite')),
                    'The destination ledger changed. Validate the selected archive again.');
                $release=$target['release'];
                $archive=self::execute([$target['python'],'-I','-S','-B',$release.'/knowledge/backend_python.py',
                    'entry','migration_bundle.py','verify-archive',$target['data'],$bundle,$manifest],
                    $release,max(0,(int)(($deadline-hrtime(true))/1_000_000_000)),null,$locks);
                check_migration($archive===['verified'=>true],
                    'Could not verify the reviewed backup. Validate the selected archive again.');
                $next=$saved+['restore'=>$marker];
                check_migration(persist_draft_option(self::OPTION,$saved,$next)==='saved',
                    'Could not save the restore progress.');
                $saved=$next;
            }
            self::require_workspace_result(self::workspace_operation($python,'reset-workspace',$identity,$locks),'reset');
            clearstatcache(true,$target['data']);
            check_migration(!file_exists($target['data']) && !is_link($target['data']),
                'Could not verify removal of the previous workspace data.');
            self::remove_wordpress_data(true);
            $release=$target['release'];
            $result=self::execute([$target['python'],'-I','-S','-B',$release.'/knowledge/managed_backend.py',
                'initialize',$release,$target['data'],TCRC_CA_BACKEND_RELEASE,$zone],$release,8,null,$locks);
            check_migration(($result['release']??null)===TCRC_CA_BACKEND_RELEASE,
                'Could not initialize the restored workspace. Retry the restore.');
            $prepared();
            $next=$saved;
            unset($next['restore']);
            check_migration(persist_draft_option(self::OPTION,$saved,$next)==='saved','Could not confirm the reset. Retry the restore.');
        } finally {
            foreach ($locks as $lock) fclose($lock);
        }
    }

    private static function removal_lock(string $path, bool $create = false) {
        $lock = self::lock_file($path, $create);
        if (!is_resource($lock) || !flock($lock, LOCK_EX | LOCK_NB)) {
            if (is_resource($lock)) fclose($lock);
            throw new RemovalNotice('The assistant is busy or a private lock could not be verified. Finish current work and retry.');
        }
        return $lock;
    }

    private static function check_removal_quiescence(string $root, array &$locks, bool $state_lock=true): void {
        self::require_removal(!self::migration_handoff_pending($root), 'Complete the pending restore before removing the assistant.');
        $config = self::config();
        self::require_removal($config !== null, 'Complete matched backend setup before removing the assistant.');
        $data = $root.'/data';
        $provider = self::removal_lock($data.'/provider/owner.lock');
        $locks[] = $provider;
        $locks[] = self::removal_lock($data.'/documents/.worker.lock', true);
        $windows = glob($data.'/tmp/ask-*');
        $quiet = self::operation($config, 'check-quiescent', $provider, $windows ? ['cleanup-abandoned'] : []);
        if (($quiet['release'] ?? null) !== TCRC_CA_BACKEND_RELEASE) {
            $reason = $quiet['error'] ?? '';
            $message = match ($reason) {
                'accounting_not_paused' => 'Pause research before continuing.',
                'accounting_fault', 'accounting_reconciliation_required', 'accounting_outstanding'
                    => RemovalNotice::ACCOUNTING_GUIDANCE,
                default => 'The matched backend could not verify that work has finished.',
            };
            throw new RemovalNotice($message, in_array($reason, ['accounting_not_paused','accounting_fault',
                'accounting_reconciliation_required','accounting_outstanding'], true) ? $reason : 'correction_busy');
        }
        if (glob($data.'/tmp/ask-*') !== [])
            throw new RemovalNotice('Wait for active or undelivered research to finish.', 'research_result_pending');
        $work = self::operation($config, 'work-pending');
        if (($work['pending'] ?? null) !== false)
            throw new RemovalNotice('Finish queued or active document and index work before continuing.', 'document_work_pending');
        if ($state_lock) $locks[] = self::removal_lock($data.'/documents/.state.lock', true);
    }

    private static function workspace_operation(string $python, string $operation, array $identity, array $locks = []): array {
        [$root, $device, $inode] = $identity;
        $package = dirname(__DIR__).'/backend';
        return self::execute([$python, '-I', '-S', '-B', $package.'/knowledge/managed_backend.py',
            $operation, $package, $root, TCRC_CA_BACKEND_RELEASE, (string)$device, (string)$inode], $package, 25, null, $locks);
    }

    private static function removal_python(array $identity): string {
        [$root] = $identity;
        migration_path($root);
        $seen = [];
        foreach (self::python_candidates() as $path) {
            $python = realpath($path);
            if (!$python || isset($seen[$python]) || !is_executable($python) ||
                $python === $root || str_starts_with($python, $root.'/')) continue;
            $seen[$python] = true;
            $result = self::workspace_operation($python, 'check-removal', $identity);
            if (in_array($result['error'] ?? null, ['unsupported_python_version', 'unsupported_python_platform', 'process_unavailable'], true))
                continue;
            self::require_workspace_result($result, 'verified');
            return $python;
        }
        throw new RemovalNotice('Could not start a supported Python interpreter for private workspace removal.');
    }

    private static function require_workspace_result(array $result, string $expected): void {
        if (($result['release'] ?? null) === TCRC_CA_BACKEND_RELEASE && ($result['workspace'] ?? null) === $expected) return;
        throw new RemovalNotice(match ($result['error'] ?? null) {
            'workspace_changed' => 'The private workspace changed during removal.',
            'unexpected_workspace_ownership', 'private_storage_unavailable' =>
                'A private workspace entry has unexpected ownership or filesystem. Ask the host to inspect it.',
            'workspace_removal_unavailable' => 'Python cannot safely remove directories on this host.',
            'workspace_removal_failed' => 'Could not remove a private workspace entry. Check storage permissions and retry.',
            default => 'Could not verify private workspace cleanup. Check storage permissions and retry.',
        });
    }

    private static function remove_option(string $option, string $message): void {
        global $wpdb;
        $report = $wpdb->suppress_errors(true);
        try {
            delete_option($option);
            // WordPress caches absence even after a failed DELETE. Check the stored row.
            clear_draft_option_cache($option);
            $remaining = $wpdb->get_var($wpdb->prepare(
                'SELECT option_id FROM %i WHERE option_name = %s', $wpdb->options, $option));
            self::require_removal($wpdb->last_error === '' && $remaining === null, $message);
        } finally {
            $wpdb->suppress_errors($report);
        }
    }

    private static function remove_wordpress_data(bool $restore = false): void {
        global $wpdb;
        foreach ([self::WORK, 'tcrc_ca_migration_cleanup', ProblemReports::PURGE, 'aurora_reference_guest_cleanup'] as $hook) {
            if ($restore && $hook === 'tcrc_ca_migration_cleanup') continue;
            self::require_removal(is_int(wp_unschedule_hook($hook, true)), 'Could not clear an assistant scheduled task.');
        }
        $report = $wpdb->suppress_errors(true);
        try {
            foreach (['tcrc_ca_mock_usage', 'tcrc_problem_reports', 'tcrc_resolution_history'] as $table) {
                self::require_removal($wpdb->query($wpdb->prepare('DROP TABLE IF EXISTS %i', $wpdb->prefix.$table)) !== false,
                    'Could not remove an assistant database table.');
            }
        } finally {
            $wpdb->suppress_errors($report);
        }
        // Shared historical options belong to this WordPress site's one assistant.
        foreach ([Organization::OPTION, ScopePolicy::OPTION, AnswerPolicy::OPTION, PublishedResearch::INDEXED_OPTION,
            Planning::PROVIDER_OPTION, Planning::BUDGET_OPTION, ProblemReports::POLICY, SiteMigration::IMPORT,
            SiteMigration::SUMMARY, 'tcrc_ca_settings', 'tcrc_ca_applicability_v1', 'tcrc_ca_openai_project',
            'tcrc_ca_original_documents', 'tcrc_ca_disposable_qualification', 'aurora_reference_website',
            'aurora_reference_research_default', 'aurora_reference_setup_started'] as $option) {
            self::remove_option($option, 'Could not clear an assistant setting.');
        }
        // Early Lite releases stored a per-account research preference on this site.
        $preference = 'aurora_reference_research_default';
        foreach (get_users(['meta_key'=>$preference, 'fields'=>'ID']) as $userId) {
            delete_user_meta($userId, $preference);
            self::require_removal(!metadata_exists('user', $userId, $preference), 'Could not clear an assistant user preference.');
        }
        self::remove_maintenance_notices();
        if (!$restore) self::remove_assistant_capabilities();
    }

    private static function remove_maintenance_notices(): void {
        global $wpdb;
        $keys = array_map(static fn($source)=>self::WORK.'_'.$source, ['upload','scheduled','manual']);
        $prefix = self::ACTION.'_';
        $names = $wpdb->get_col($wpdb->prepare("SELECT option_name FROM %i WHERE option_name LIKE %s OR option_name LIKE %s",
            $wpdb->options, $wpdb->esc_like('_transient_'.$prefix).'%', $wpdb->esc_like('_transient_timeout_'.$prefix).'%'));
        self::require_removal($wpdb->last_error === '', 'Could not read assistant maintenance notices.');
        $pattern = '/^_transient_(?:timeout_)?('.preg_quote($prefix,'/').'[0-9]+)$/D';
        foreach ($names as $name) {
            if (preg_match($pattern, $name, $match)) $keys[] = $match[1];
        }
        if (wp_using_ext_object_cache()) {
            foreach (get_users(['fields'=>'ID']) as $id) $keys[] = $prefix.$id;
        }
        foreach (array_unique($keys) as $key) {
            $message = 'Could not clear an assistant maintenance notice.';
            if (wp_using_ext_object_cache()) {
                delete_transient($key);
                self::require_removal(get_transient($key) === false, $message);
            }
            self::remove_option('_transient_'.$key, $message);
            self::remove_option('_transient_timeout_'.$key, $message);
        }
    }

    private static function remove_assistant_capabilities(): void {
        $caps = [Policy::MANAGE, 'tcrc_ca_research', 'tcrc_ca_advanced'];
        foreach ($caps as $cap) {
            foreach (get_users(['capability'=>$cap]) as $user) {
                if (!array_key_exists($cap, $user->caps)) continue;
                $user->remove_cap($cap);
                $stored = get_user_meta($user->ID, $user->cap_key, true);
                self::require_removal(!is_array($stored) || !array_key_exists($cap, $stored),
                    'Could not clear an assistant user capability.');
            }
            foreach (array_keys(wp_roles()->roles) as $role) {
                $object = get_role($role);
                if (!array_key_exists($cap, $object->capabilities)) continue;
                $object->remove_cap($cap);
                $stored = get_option(wp_roles()->role_key, []);
                self::require_removal(!array_key_exists($cap, $stored[$role]['capabilities'] ?? []),
                    'Could not clear an assistant role capability.');
            }
        }
    }
}
