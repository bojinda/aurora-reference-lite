<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;
require_once __DIR__.'/SettingsHelp.php';

final class ManagedProviderAdmin {
    public const ACTION = 'tcrc_ca_managed_provider';
    private const ANSWER_MODEL = '6100994aa08c7b6572f8df97cfeb2d147c9ea126a78fcc8c31e9afec12d55018';
    private const PROJECT = 'tcrc_ca_openai_project';
    private const FUNDING_ERRORS = ['migration_allocation_project_changed',
        'funding_openai_not_authorized','funding_openai_project_changed','provider_funding_not_authorized'];

    public static function project(): string {
        clear_draft_option_cache(self::PROJECT);
        $project = get_option(self::PROJECT, '');
        return is_string($project) ? $project : '';
    }

    private static function context(?string &$problem = null): array {
        $problem = 'wordpress_operator_session_required';
        try {
            $actor = get_current_user_id();
            ProfileResearchAuthority::fresh_session($actor, wp_get_session_token(), wp_create_nonce('wp_rest'));
            foreach ([self::PROJECT, Organization::OPTION, ScopePolicy::OPTION, ResearchDate::OPTION,
                      PublishedResearch::INDEXED_OPTION] as $option) clear_draft_option_cache($option);
            $problem = 'wordpress_research_context_required';
            $snapshot = preview_snapshot($actor);
            $schema = $snapshot['context'];
            if ($schema === null) return [];
            $problem = 'wordpress_administrator_required';
            if (!Policy::permits($snapshot['facts'], 'standard'))
                return [];
            $problem = 'wordpress_collection_access_required';
            $collections = PublishedResearch::collections($snapshot['available']);
            if (!$collections) return [];
            $problem = 'wordpress_publication_scope_unavailable';
            $publication=DocumentIntakeAdmin::publication_compatibility();
            if ($publication !== true) return [];
            $project = self::project();
            $roles = array_values($snapshot['facts']['roles']);
            sort($roles, SORT_STRING);
            $problem = 'policy_snapshot_unavailable';
            $policy = profile_policy_snapshot();
            $problem = 'invalid_indexed_settings';
            $indexed = PublishedResearch::indexed_settings();
            $problem = null;
            return ['policy'=>$policy, 'indexed'=>$indexed,
                'collections'=>array_column($collections, 'id'),
                'project'=>$project, 'subject'=>['account'=>$actor, 'roles'=>$roles, 'modes'=>['standard']]];
        } catch (\Throwable $error) {
            return [];
        }
    }

    private static function number($value, int $maximum): int {
        if (!is_string($value) || !preg_match('/\A[0-9]{1,15}\z/D', $value) || (int)$value > $maximum)
            throw new \RuntimeException('invalid');
        return (int)$value;
    }

    private static function migration_accounting(): array {
        clear_draft_option_cache(SiteMigration::SUMMARY);
        $summary=get_option(SiteMigration::SUMMARY,[]);
        $binding=[];
        foreach (['manifest','historical_ledger','destination_ledger'] as $key) {
            $value=$summary[$key]??null;
            if (!is_string($value) || !preg_match('/\A[a-f0-9]{64}\z/D',$value)) return [];
            $binding[$key]=$value;
        }
        return $binding;
    }

    public static function handle(): void {
        if (!BackendSetup::site() || !manage() || wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')
            wp_die('Access denied.', '', ['response'=>403]);
        $action = wp_unslash($_POST['operation'] ?? '');
        if (!in_array($action, ['pause','recover','enable','credential','model','funding','project','reconcile-migration','verify_connection'], true))
            wp_die('Invalid action.', '', ['response'=>400]);
        check_admin_referer(self::ACTION.'_'.$action);
        $key = $action==='credential' ? wp_unslash($_POST['credential'] ?? null) : null;
        unset($_POST['credential'],$_REQUEST['credential']);
        $inline = $action==='reconcile-migration' && wp_unslash($_POST['inline']??null)==='1';
        $entered = [];
        $tab = in_array($action, ['funding','reconcile-migration'], true) ? 'limits' : 'providers';
        $result = ['error'=>'invalid'];
        try {
            $request = ['action'=>$action, 'actor'=>get_current_user_id()];
            if (!in_array($action, ['pause','recover','reconcile-migration','verify_connection'], true))
                $request['revision'] = self::number(wp_unslash($_POST['revision'] ?? null), PHP_INT_MAX);
            $guarded = null;
            switch ($action) {
                case 'reconcile-migration':
                    $fields=['allocation','other_cost','other_tokens','total_tokens','project','allocation_kind','quota_scope'];
                    foreach ($fields as $field) {
                        $entered[$field]=wp_unslash($_POST[$field]??'');
                    }
                    $binding=self::migration_accounting();
                    $review=wp_unslash($_POST['review']??null);
                    if (!$binding || !is_string($review) || !preg_match('/\A[a-f0-9]{64}\z/D',$review))
                        throw new \RuntimeException('stale_migration_accounting_review');
                    $request += $binding + ['review'=>$review];
                    foreach ($entered as $field=>$value) {
                        if (!is_string($value)) throw new \RuntimeException('invalid');
                        $request[$field]=match ($field) {
                            'allocation','other_cost'=>UsageAdmin::money($value),
                            'other_tokens'=>self::number($value,10**12),
                            'total_tokens'=>$value===''?null:self::number($value,10**12),
                            default=>$value,
                        };
                    }
                    if ($request['quota_scope']==='') unset($request['quota_scope']);
                    $project=$request['project'];
                    $guarded=static function () use ($project): array {
                        clear_draft_option_cache(self::PROJECT);
                        $old=get_option(self::PROJECT,null);
                        if ($old===$project || persist_draft_option(self::PROJECT,$old,$project)==='saved')
                            return ['saved'=>true];
                        return ['error'=>'reviewed_project_save_failed'];
                    };
                    $field=null;
                    break;
                case 'enable':
                    $identity = wp_unslash($_POST['identity'] ?? null);
                    if (!is_string($identity) || !preg_match('/\A[a-f0-9]{64}\z/D', $identity))
                        throw new \RuntimeException('invalid');
                    $request['identity'] = $identity;
                    $request['quota_revision'] = self::number(wp_unslash($_POST['quota_revision'] ?? null), PHP_INT_MAX);
                    break;
                case 'verify_connection':
                    $connection = wp_unslash($_POST['connection'] ?? null);
                    $expected = wp_unslash($_POST['credential_revision'] ?? null);
                    if ($connection!=='openai-default' || !is_string($expected) || !preg_match('/\A[a-f0-9]{64}\z/D',$expected))
                        throw new \RuntimeException('invalid');
                    $request += ['connection'=>$connection, 'credential_revision'=>$expected, 'project'=>self::project()];
                    break;
                case 'credential':
                    $expected = wp_unslash($_POST['credential_revision'] ?? null);
                    $connection = wp_unslash($_POST['connection'] ?? 'openai-default');
                    if (!is_string($key) || strlen($key)<1 || strlen($key)>515 ||
                        !is_string($expected) || !preg_match('/\A(?:missing|(?:empty-)?[a-f0-9]{64})\z/D', $expected))
                        throw new \RuntimeException('invalid');
                    if ($connection!=='openai-default') throw new \RuntimeException('invalid');
                    $request += ['key'=>$key, 'credential_revision'=>$expected, 'connection'=>$connection];
                    break;
                case 'model':
                    $id = wp_unslash($_POST['model'] ?? null);
                    $effort = wp_unslash($_POST['effort'] ?? null);
                    if ($id !== self::ANSWER_MODEL || $effort !== 'medium') throw new \RuntimeException('invalid');
                    $request += ['model'=>$id, 'effort'=>$effort,
                        'catalogue_revision'=>self::number(wp_unslash($_POST['catalogue_revision'] ?? null), PHP_INT_MAX)];
                    break;
                case 'funding':
                    $providers = wp_unslash($_POST['funded_provider'] ?? []);
                    if (!is_array($providers) || count($providers) > 32 || array_filter($providers,
                        static fn($id) => $id!=='openai-default')
                        || wp_unslash($_POST['confirm_funding'] ?? null) !== '1')
                        throw new \RuntimeException('invalid_provider_funding');
                    $project = in_array('openai-default', $providers, true) ? wp_unslash($_POST['funding_project'] ?? '') : null;
                    if ($project !== null && (!is_string($project) || !preg_match('/\Aproj_[A-Za-z0-9_-]{1,100}\z/D', $project)))
                        throw new \RuntimeException('project_required');
                    $ceilings = [];
                    $values = wp_unslash($_POST['provider_ceiling'] ?? []);
                    if (!is_array($values) || count($values) > 32) throw new \RuntimeException('invalid_provider_funding');
                    foreach ($values as $id=>$value) {
                        if ($id!=='openai-default' || !is_string($value)) throw new \RuntimeException('invalid_provider_funding');
                        if (trim($value) !== '') $ceilings[$id] = UsageAdmin::money(trim($value));
                    }
                    $request += ['connections'=>array_values($providers), 'project'=>$project, 'ceilings'=>(object)$ceilings];
                    break;
                case 'project':
                    $project = wp_unslash($_POST['project'] ?? null);
                    $previous = wp_unslash($_POST['previous_project'] ?? null);
                    if (!is_string($project) || !preg_match('/\Aproj_[A-Za-z0-9_-]{1,100}\z/D', $project) ||
                        !is_string($previous)) throw new \RuntimeException('invalid');
                    $request['action'] = 'guard';
                    $request['project'] = $project;
                    $guarded = static function () use ($project, $previous): array {
                        clear_draft_option_cache(self::PROJECT);
                        $old = get_option(self::PROJECT, null);
                        if (($old ?? '') !== $previous) return ['error'=>'stale_control'];
                        // Use the same CAS helper used by the release selector. This
                        // option supplies the OpenAI project, never spending authority.
                        return persist_draft_option(self::PROJECT, $old, $project) === 'saved'
                            ? ['saved'=>true] : ['error'=>'stale_control'];
                    };
                    break;
            }
            $result = BackendSetup::provider_control($request, $guarded, $action === 'enable' ? self::context(...) : null);
        } catch (\Throwable $error) {
            if ($action === 'funding')
                $result = ['error'=>in_array($error->getMessage(), ['project_required','invalid_provider_funding'], true)
                    ? $error->getMessage() : 'invalid_provider_funding'];
            if ($action==='reconcile-migration' && $error->getMessage()==='stale_migration_accounting_review')
                $result=['error'=>'stale_migration_accounting_review'];
        }
        if ($action==='enable' && ($result['saved']??false)===true) SetupWizard::completed();
        $notice = isset($result['saved']) ? ($result['saved'] ? 'saved' : 'no_interruption') : ($result['error'] ?? 'unconfirmed');
        if ($action==='reconcile-migration') {
            if (($result['saved']??false)!==true) {
                $field ??= match ($notice) {
                    'migration_allocation_project_changed' ,'project_required'=>'project','invalid_migration_allocation','migration_billing_period_unverified'=>'allocation_kind',
                    'migration_shared_quota_unresolved'=>'quota_scope','migration_allocation_exceeded'=>'other_cost',
                    'token_limit'=>'other_tokens','dollar_limit'=>'allocation',default=>'',
                };
                $message=$notice==='invalid'?'Enter a valid value for this field.':self::message($notice);
                if ($inline) wp_send_json_error(compact('field','message'),422);
                self::render_migration_accounting('migration',$entered,$field,$message);
                exit;
            }
            if ($inline) wp_send_json_success(['saved'=>true]);
            wp_safe_redirect(maintenance_url('migration'),303);
            exit;
        }
        $query = ['provider_notice'=>sanitize_key($notice)];
        if (in_array($request['connection'] ?? '', ['openai-default'], true))
            $query['provider_connection'] = $request['connection'];
        $step=match($action) {'funding'=>'spending','enable'=>'ready',default=>'openai'};
        $destination=SetupWizard::return_to($step,dashboard_url($tab));
        wp_safe_redirect(add_query_arg($query,$destination).($action === 'funding' ? '#provider-funding' : ''),303);
        exit;
    }

    private static function form(string $action, array $fields = []): void {
        $stage=match($action) {'funding'=>'spending','enable'=>'ready',default=>'openai'};
        echo '<form method="post" action="'.esc_url(SetupWizard::post_url($stage)).'">';
        wp_nonce_field(self::ACTION.'_'.$action);
        foreach (['action'=>self::ACTION, 'operation'=>$action] + $fields as $name=>$value)
            echo '<input type="hidden" name="'.esc_attr($name).'" value="'.esc_attr((string)$value).'">';
    }

    public static function message(string $code): string {
        return match ($code) {
            'saved' => 'Saved. The status below reflects the current ledger.',
            'no_interruption' => 'No interrupted operation found.',
            'accounting_busy', 'setup_busy' => 'An execution or release change holds the accounting lock. Pause remains available.',
            'stale_control', 'profile_changed', 'stale_policy', 'stale_model_catalogue', 'credential_changed' => 'Settings changed. Review the current values and submit again.',
            'answer_credential_unavailable' => 'Save a key for the selected answer provider.',
            'selector_credential_unavailable' => 'Save a key for the selected evidence protection or refinement provider.',
            'invalid_provider_key' => 'Check the API key and the provider you selected.',
            'credential_unavailable' => 'Stage a usable OpenAI credential.',
            'reviewed_project_save_failed' => 'Allocation saved. Save the reviewed OpenAI project under Provider settings.',
            'project_required' => 'Save the OpenAI project ID for the selected OpenAI stage.',
            'migration_allocation_anthropic_only' => 'The historical allocation covers a retired provider. Reconcile a compatible backup with an independent OpenAI allocation before enabling research.',
            'openai_embedding_index_unavailable' => 'The selected OpenAI embedding model has no index for the current publication.',
            'embedding_publication_unknown' => 'Publish a reviewed document before building an index or enabling research.',
            'embedding_scope_unreviewed' => 'Review and publish the collection scope before building an index.',
            'embedding_publication_changed', 'document_index_plan_changed' => 'The publication changed. Refresh and review the embedding build again.',
            'local_index_interrupted', 'embedding_index_interrupted' => 'The document worker stopped during the index build. Check recorded usage before building again.',
            'embedding_corpus_limit' => 'This older library exceeds 4,096 passages. Reduce the published library before rebuilding the index.',
            'embedding_input_limit', 'embedding_body_limit' => 'A published passage is too large to index. Split the passage and review it again.',
            'embedding_index_token_limit' => 'This build exceeds the 1,000,000 new embedding token limit. For an older library without reusable vectors, reduce published searchable text before rebuilding.',
            'embedding_index_scope_denied' => 'The administrator must have access to all collections included in this OpenAI index.',
            'indexing_budget' => 'The shared budget cannot cover the estimated indexing cost.',
            'index_charge_unconfirmed' => 'The provider charge could not be confirmed. Review accounting before starting another build.',
            'embedding_index_unavailable' => 'The build could not complete. Review recorded usage before trying again.',
            'local_index_storage_unavailable', 'embedding_index_storage_unavailable', 'unsafe_embedding_index', 'embedding_index_changed', 'invalid_embedding_index' => 'The index or its source files could not be verified. Check the private workspace in Backend & updates.',
            'wordpress_operator_session_required' => 'Sign in again with an administrator account that can manage the assistant.',
            'wordpress_research_context_required' => 'Save a valid Research context configuration.',
            'wordpress_administrator_required' => 'Sign in as a WordPress administrator with the required management capabilities.',
            'wordpress_collection_access_required' => 'Grant this administrator access to a research collection under Collection access.',
            'wordpress_publication_scope_unavailable' => 'The backend could not read the reviewed publication scope. Check readiness in Backend & updates.',
            'wordpress_publication_scope_conflict' => 'The published collection scope conflicts with Research context. Review the published scope in Document intake.',
            'invalid_indexed_settings' => 'The research settings could not be verified. Check the matched backend in Maintenance.',
            'openai_embedding_model_unavailable' => 'OpenAI did not list text-embedding-3-small for this project. Check model access and API key permissions, then verify the connection again. New work that needs embeddings is unavailable.',
            'openai_answer_model_unavailable' => 'OpenAI did not list GPT-6.2 Sol for this project. Check the project’s model access and API key permissions in OpenAI, then verify the connection again.',
            'openai_evidence_model_unavailable' => 'Evidence-first and Economy require GPT-6 Luna. OpenAI did not list it for this project. Check model access and API key permissions in OpenAI, then verify the connection again.',
            'approved_answer_model_required' => 'Set up the approved GPT-6.2 Sol answer model in OpenAI connection settings.',
            'recovery_required', 'accounting_unavailable' => 'Check accounting and recover any interrupted operations under Provider settings.',
            'wordpress_prerequisites' => 'Save valid research instructions and context, and grant administrator access to a published collection.',
            'publication_access_required' => 'This administrator needs access to an indexed published collection.',
            'publication_index_or_profile_unavailable' => 'Verify the saved model profile and a compatible index for the current publication.',
            'ordinary_profile_unavailable', 'policy_snapshot_unavailable' => 'Verify the saved model assignment and research instructions.',
            'site_daily_limit' => 'The installation-wide daily query limit has been reached.',
            'query_policy_review_required' => 'Review the previous query restrictions under Usage and confirm a daily query policy.',
            'stale_migration_accounting_review' => 'The ledger or billing period changed. Review the current accounting before submitting again.',
            'migration_reconciliation_blocked' => 'Historical obligations or the destination baseline could not be reconciled.',
            'migration_shared_quota_unresolved' => 'Resolve the shared query accounting before authorizing this installation.',
            'migration_historical_spending_required' => 'Applicable spending must include the recorded historical spending for the shared allocation.',
            'migration_allocation_exceeded' => 'The proposed limits exceed the remaining reviewed allocation for this billing period.',
            'migration_allocation_project_changed' => 'Use the OpenAI project named in the approved allocation.',
            'funding_openai_not_authorized' => 'OpenAI is not authorized to spend from the current budget.',
            'funding_openai_project_changed' => 'The configured OpenAI project differs from the project authorized to spend.',
            'provider_funding_not_authorized' => 'The selected providers need spending authorization.',
            'provider_funding_unavailable' => 'Provider funding could not be verified. Check the accounting ledger.',
            'invalid_provider_funding' => 'Select the providers and explicitly confirm their spending authorization.',
            'migration_allocation_expired' => 'Authorize the recurring monthly allocation under Cost & query limits.',
            'migration_recurring_period' => 'Authorize a recurring monthly allocation after the reviewed migration period ends.',
            'migration_billing_period_unverified' => 'The source and destination accounting timezones differ. This workflow cannot verify a shared billing period.',
            'migration_already_reconciled' => 'Migration accounting already has an authorized decision.',
            'global_limit', 'dollar_limit' => 'The remaining global dollar allowance cannot cover the maximum reservation.',
            'spending_limit' => 'The available dollar or token allowance cannot cover the reservation. Review Cost & query limits.',
            'paused' => 'Research is paused. Enable it in setup or Settings before asking a question.',
            'token_limit' => 'The remaining token allowance cannot cover the maximum reservation.',
            'provider_dollar_limit_openai-default' => 'The OpenAI monthly ceiling cannot cover the maximum reservation.',
            'accounting_fault', 'paused_fault_free_required', 'outstanding_live_request', 'outstanding_embedding_operation' => 'Pause and drain research, then resolve any accounting holds before changing configuration.',
            default => 'The accounting action could not be confirmed. Review the current status.',
        };
    }

    public static function recorded_history(): ?array {
        $binding=self::migration_accounting();
        if (!$binding) return get_option(SiteMigration::IMPORT,null)===null ? [] : null;
        $state=BackendSetup::provider_control(['action'=>'migration-history','actor'=>get_current_user_id()]+$binding);
        return $state['history']??null;
    }

    public static function render_migration_accounting(string $page='usage',array $entered=[],string $field='',string $error=''): void {
        if (!BackendSetup::site() || !manage() || !($binding=self::migration_accounting())) return;
        $state=BackendSetup::provider_control(['action'=>'migration-history','actor'=>get_current_user_id()]+$binding);
        $history=$state['history']??null;
        if (!is_array($history)) {
            echo '<p>Historical accounting is unavailable. Check the matched backend and retained history.</p>';
            return;
        }
        $decision=$state['decision'];
        if ($page==='limits') {
            echo $decision!==null?'<p>Migration accounting reconciled successfully.</p>':
                '<p>Paid research is paused. <a href="'.esc_url(maintenance_url('migration')).'">Review the imported allocation</a>.</p>';
            return;
        }
        echo '<section class="tcrc-dash-panel"><h2>Imported historical usage</h2><p>'.
            (int)$history['settlements'].' settlements · '.esc_html(UsageAdmin::format_money($history['settled_cost'])).
            ' · '.esc_html(number_format_i18n($history['settled_tokens'])).' tokens · '.(int)$history['quota_audits'].' quota audits</p>';
        if ($page==='usage') {echo '</section>';return;}
        echo '<p>'.esc_html($state['period']).' · '.esc_html(UsageAdmin::format_money($history['period_cost'])).
            ' recorded · '.esc_html(number_format_i18n($history['period_tokens'])).' tokens · '.
            (int)$history['active_requests'].' outstanding obligations</p>';
        if ($decision!==null) {
            echo '<p>Migration accounting reconciled successfully. Reviewed destination allocation for '.
                esc_html($decision['period']).' was '.esc_html(UsageAdmin::format_money($decision['remaining'])).'.</p></section>';
            return;
        }
        if (empty($state['review'])) {
            echo '<p>Resolve the recorded accounting fault or outstanding obligations before authorizing an allocation.</p></section>';
            return;
        }
        $defaults=$state['defaults'];
        $values=['allocation'=>isset($defaults['allocation'])?UsageAdmin::money_input($defaults['allocation']):'','total_tokens'=>$defaults['total_tokens']??'',
            'project'=>self::project()?:($defaults['project']??''),'other_cost'=>'','other_tokens'=>'',
            'allocation_kind'=>'','quota_scope'=>''];
        foreach (array_keys($values) as $name)
            if (isset($entered[$name]) && is_string($entered[$name])) $values[$name]=$entered[$name];
        self::form('reconcile-migration',['review'=>$state['review']]);
        echo '<h3>Authorize this installation’s allocation ';
        settings_help('migration-accounting', 'Authorize this installation’s allocation');
        echo '</h3><p>Include spending outside this archive and amounts reserved for other sites. '.
            'For a shared allocation, the recorded applicable usage is deducted automatically. Research stays paused.</p>';
        $input=static function($name,$label,$help='')use($values,$field,$error) {
            $id='tcrc-allocation-'.$name;
            echo '<p><label for="'.esc_attr($id).'">'.esc_html($label).'</label> ';
            if ($help!=='') settings_help($help,$label);
            echo ' <input id="'.esc_attr($id).'" name="'.esc_attr($name).'"';
            if ($name==='project') {
                echo ' maxlength="105" pattern="proj_[a-zA-Z0-9_\-]+"';
            } else {
                $decimal=in_array($name,['allocation','other_cost'],true);
                echo ' inputmode="'.esc_attr($decimal?'decimal':'numeric').'"';
                if ($name!=='total_tokens') echo ' required';
            }
            echo ' value="'.esc_attr($values[$name]).'">';
            if ($field===$name) echo ' <span role="alert">'.esc_html($error).'</span>';
            echo '</p>';
        };
        $choice=static function($name,$label,$choices,$help)use($values,$field,$error) {
            $id='tcrc-allocation-'.$name;
            echo '<p><label for="'.esc_attr($id).'">'.esc_html($label).'</label> ';
            settings_help($help,$label);
            echo ' <select id="'.esc_attr($id).'" required name="'.esc_attr($name).'"><option value="">Select</option>';
            foreach ($choices as $v=>$text) echo '<option value="'.esc_attr($v).'" '.selected($values[$name],$v,false).'>'.esc_html($text).'</option>';
            echo '</select>';
            if ($field===$name) echo ' <span role="alert">'.esc_html($error).'</span>';
            echo '</p>';
        };
        $choice('allocation_kind','Provider allocation',['shared'=>'OpenAI project · shared with the source',
            'independent'=>'OpenAI project · separate funds'], 'migration-allocation-kind');
        $input('project','Destination OpenAI project','migration-allocation-project');
        $input('allocation','Total approved USD this period','migration-allocation-amount');
        $input('total_tokens','Total token limit (blank for unlimited)');
        $input('other_cost','Additional USD spent or reserved elsewhere (enter 0 if none)','migration-elsewhere');
        $input('other_tokens','Additional tokens spent or reserved elsewhere (enter 0 if none)');
        if ($history['period_questions']>0) $choice('quota_scope','Historical query accounting',[
            'separate'=>'Allocated separately or already reduced for prior use','shared'=>'Still shared with another site'], 'migration-quota-scope');
        echo '<p><output data-allocation-preview data-cost="'.(int)$defaults['applicable_cost'].
            '" data-tokens="'.(int)$defaults['applicable_tokens'].'"></output></p>';
        echo '<p role="status" data-allocation-feedback>'.esc_html($field===''?$error:'').'</p>';
        echo '<p class="submit">';
        submit_button('Confirm allocation','primary','submit',false);
        settings_help('migration-confirm-allocation','Confirm allocation');
        echo '</p>';
        echo '</form></section>';
    }

    private static function connection_status(array $info): string {
        $credential = $info['revision'] ?? null;
        return match ($info['status'] ?? '') {
            'verified'=>'Verified', 'verification_failed'=>'Verification failed',
            'not_configured'=>'Not configured', 'unverified'=>'Saved, awaiting verification',
            'unsupported'=>'Verification unavailable',
            default=>is_string($credential) && str_starts_with($credential,'empty-')
                ? 'Save interrupted, ready to replace' : 'Unavailable',
        };
    }

    public static function render_funding(array $state, bool $guided=false): void {
        if (!isset($state['funding'])) return;
        $funding = $state['funding'];
        $providers = $state['funding_options'] ?? [];
        $summary = $state['summary'];
        $editable = $summary['paused'] && !$summary['fault'] && !$summary['active_requests'];
        echo '<section class="tcrc-dash-panel" id="provider-funding"><h2>'.($guided?'Approve API spending':'Provider funding ');
        if (!$guided) settings_help('provider-funding', 'Provider funding');
        echo '</h2>';
        if (isset($_GET['provider_notice']))
            echo '<p role="status">'.esc_html(self::message(sanitize_key(wp_unslash($_GET['provider_notice'] ?? '')))).'</p>';
        if ($guided) {
            if (($funding['source']??null)!=='default') {
                echo '<p><a href="'.esc_url(dashboard_url('limits').'#provider-funding').
                    '">Review existing spending approval in Usage</a>.</p></section>';
                return;
            }
            if (!$editable) {
                echo '<p>Pause research and let outstanding work finish before approving spending.</p></section>';
                return;
            }
            self::form('funding',['revision'=>$state['configuration_revision'],'funded_provider[]'=>'openai-default',
                'funding_project'=>self::project()]);
            echo '<p>OpenAI bills your project directly. This approval lets Aurora use the saved limits. Approve indexing and enable research separately.</p>';
            echo '<p><label><input type="checkbox" name="confirm_funding" value="1" required> I approve OpenAI charges from Aurora within these limits.</label></p>';
            submit_button('Approve OpenAI spending','secondary');
            echo '</form></section>';
            return;
        }
        echo '<p>Authorized providers share the monthly spending and token ceilings above. Saving provider funding leaves the ceilings, migration decision and recorded usage in place.</p>';
        if ($funding['source'] === 'migration')
            echo '<p>The selections below come from the existing migration allocation. Confirm a new selection to change which providers can use the remaining budget.</p>';
        if ($funding['source'] === 'default')
            echo '<p>Approve the configured OpenAI project here before building a paid index or enabling research.</p>';
        if ($editable) self::form('funding', ['revision'=>$state['configuration_revision']]);
        echo '<div class="tcrc-provider-funding-table" tabindex="0" role="region" aria-label="Provider ceilings and usage">
            <table class="widefat"><thead><tr><th scope="col">Provider</th><th scope="col">Monthly ceiling (USD) '; settings_help('provider-ceilings','Monthly ceiling'); echo '</th>
            <th scope="col">Recorded</th><th scope="col">Reserved</th><th scope="col">Uncertain</th><th scope="col">Remaining</th></tr></thead><tbody>';
        foreach ($providers as $id=>$label) {
            $amounts = $funding['spending'][$id] ?? [];
            $ceiling = $amounts['ceiling'] ?? null;
            echo '<tr><th scope="row">';
            if ($editable) echo '<label><input type="checkbox" name="funded_provider[]" value="'.esc_attr($id).'" '.
                checked(in_array($id, $funding['connections'], true), true, false).'> '.esc_html($label).'</label>';
            else echo esc_html($label.($funding['source'] === 'default' ? '' :
                (in_array($id, $funding['connections'], true) ? ' · Authorized' : ' · Unauthorized')));
            echo '</th><td>';
            if ($editable)
                echo '<input type="text" inputmode="decimal" size="12" aria-label="'.esc_attr($label.' monthly ceiling in USD').
                    '" name="provider_ceiling['.esc_attr($id).']" value="'.
                    esc_attr($ceiling === null ? '' : UsageAdmin::money_input($ceiling)).'">';
            else echo esc_html($ceiling === null ? 'Shared allowance' : UsageAdmin::format_money($ceiling));
            echo '</td>';
            foreach (['settled_cost','reserved_cost','uncertain_cost','available'] as $key)
                echo '<td>'.esc_html(UsageAdmin::format_money((int)($amounts[$key] ?? 0))).'</td>';
            echo '</tr>';
        }
        echo '</tbody></table></div>';
        echo '<p>Leave a ceiling blank to use the available global budget. Enter zero to prevent paid usage for that provider.</p>';
        if (!$editable) {
            echo '<p>Pause and drain research before changing provider funding.</p></section>';
            return;
        }
        echo '<p><label for="tcrc-funding-project">Authorized OpenAI project</label> ';
        settings_help('provider-funding-project', 'Authorized OpenAI project');
        echo ' <input id="tcrc-funding-project" name="funding_project" maxlength="105" pattern="proj_[A-Za-z0-9_\-]+" value="'.
            esc_attr($funding['openai_project'] ?? self::project()).'"> Required when OpenAI is selected.</p>';
        echo '<p><label><input type="checkbox" name="confirm_funding" value="1" required> I authorize the selected providers to use the existing budget.</label></p>';
        echo '<p class="submit">';
        submit_button('Save provider funding', 'primary', 'submit', false);
        settings_help('save-provider-funding', 'Save provider funding');
        echo '</p>';
        echo '</form></section>';
    }

    public static function setup_status(bool $activation=false): array {
        $request=['action'=>'status','actor'=>get_current_user_id(),'project'=>self::project()];
        $prerequisite=null;
        $context=$activation ? self::context($prerequisite) : [];
        $status=BackendSetup::provider_control($request + $context);
        if ($activation && $prerequisite!==null) $status['configuration_problem']=$prerequisite;
        return $status;
    }

    public static function setup_model_ready(array $state): bool {
        return ($state['assignment']['id']??null)===self::ANSWER_MODEL &&
            ($state['assignment']['effort']??null)==='medium' &&
            !in_array('gpt-6.2-sol',$state['connections']['openai-default']['missing_models']??[],true);
    }

    private static function answer_model_setup(array $state, bool $guided=false): void {
        if (empty($state['api_ready'])) return;
        $missing=$state['connections']['openai-default']['missing_models']??[];
        if (in_array('gpt-6.2-sol',$missing,true))
            echo '<p role="status">'.esc_html(self::message('openai_answer_model_unavailable')).'</p>';
        if (in_array('text-embedding-3-small',$missing,true))
            echo '<p role="status">'.esc_html(self::message('openai_embedding_model_unavailable')).'</p>';
        if (in_array('gpt-6-luna',$missing,true)) {
            $message=$guided
                ? 'OpenAI did not list a model required for Evidence-first and Economy. Check model access and API key permissions in OpenAI, then verify the connection again.'
                : self::message('openai_evidence_model_unavailable');
            echo '<p role="status">'.esc_html($message).'</p>';
        }
        if (in_array('gpt-6.2-sol',$missing,true) || self::setup_model_ready($state)) return;
        if (!empty($state['qualified_answer_archived'])) {
            echo '<p>Incompatible private predecessor settings. Recover the matched predecessor to review its model configuration before using Lite.</p>';
            return;
        }
        if (!empty($state['paused']) && empty($state['fault']) && empty($state['outstanding'])) {
            foreach ($state['models']??[] as $model) {
                if ($model['id']!==self::ANSWER_MODEL) continue;
                self::form('model',['revision'=>$state['revision'],'catalogue_revision'=>$state['catalogue_revision'],
                    'model'=>self::ANSWER_MODEL,'effort'=>'medium']);
                echo '<p>GPT-6.2 Sol generates the answers.</p>';
                submit_button('Use GPT-6.2 Sol','secondary');
                echo '</form>';
                return;
            }
        }
        echo '<p>To set up the approved answer model, pause research and resolve any outstanding usage.</p>';
    }

    public static function render_connection_setup(array $state): void {
        $notice=wp_unslash($_GET['provider_notice']??null);
        if (is_string($notice) && $notice!=='saved')
            echo '<p role="alert">'.esc_html(self::message(sanitize_key($notice))).'</p>';
        if (!isset($state['revision'])) {
            echo '<p>The private workspace could not confirm the OpenAI settings. Check Hosting before trying again.</p>';
            return;
        }
        self::connection_forms($state,true);
        self::answer_model_setup($state,true);
    }

    public static function render_enable(array $state): void {
        if (empty($state['ready'])) return;
        self::form('enable',['revision'=>$state['revision'],'identity'=>$state['identity'],
            'quota_revision'=>$state['quota_revision']]);
        submit_button('Enable research','primary','submit',false);
        settings_help('managed-enable','Enable Standard research');
        echo '</form>';
    }

    private static function connection_forms(array $state, bool $guided): void {
        $revision=['revision'=>$state['revision']];
        $editable=$state['paused'] && !$state['fault'] && !$state['outstanding'];
        if (!$guided) echo '<p>Verification checks model-list access. It does not test generation, embedding permissions or spending authority. A key restricted from listing models can still be usable for research.</p>';
        $connection='openai-default';
        $info=$state['connections'][$connection]??null;
        $models_missing=!empty($info['missing_models']);
        $project=self::project();
        if ($guided) {
            echo '<fieldset class="aurora-connection"><legend>Project and API key</legend>';
            echo '<p>Save the project ID, enter a key from that project, then verify the connection here.</p>';
        }
        if ($editable && (!$guided || $project==='' || ($info['status']??null)!=='verified' || $models_missing)) {
            self::form('project', $revision + ['previous_project'=>$project]);
            echo '<p><label for="tcrc-hosted-project">OpenAI project ID</label> ';
            settings_help('project','Project ID');
            echo ' <input id="tcrc-hosted-project" name="project" maxlength="105" required value="'.esc_attr($project).'"></p>';
            submit_button('Save project', 'secondary');
            echo '</form>';
        }
        if (is_array($info) && (!$guided || $project!=='')) {
            echo '<p>OpenAI connection · '.esc_html(self::connection_status($info)).'</p>';
            $credential=$info['revision']??null;
            if ($editable && $credential!==null && (!$guided || $info['status']!=='verified' || $models_missing)) {
                self::form('credential', $revision + ['credential_revision'=>$credential,'connection'=>$connection]);
                echo '<p><label for="tcrc-hosted-credential">OpenAI API key</label>';
                settings_help('credential','API key');
                echo ' <input id="tcrc-hosted-credential" type="password" name="credential" required maxlength="515" autocomplete="new-password"></p>';
                submit_button('Save OpenAI credential','secondary');
                echo '</form>';
            }
            if (!empty($info['can_verify']) && (!$guided || $info['status']!=='verified' || $models_missing)) {
                self::form('verify_connection',['credential_revision'=>$credential,'connection'=>$connection]);
                submit_button('Verify OpenAI connection','secondary');
                echo '</form>';
            }
        }
        if ($guided) echo '</fieldset>';
    }

    public static function render(): void {
        if (!BackendSetup::site() || !manage()) return;
        $actor = get_current_user_id();
        $prerequisite = null;
        $context = self::context($prerequisite) + ['project'=>self::project()];
        $state = BackendSetup::provider_control(['action'=>'status', 'actor'=>$actor] + $context);
        if (!empty($state['credential_cleanup'])) {
            // Cleanup has its own exclusive owner boundary. A busy owner
            // leaves the staging name for the next authenticated visit.
            ProfileResearchAuthority::fresh_session($actor, wp_get_session_token(), wp_create_nonce('wp_rest'));
            $cleanup = BackendSetup::provider_control(['action'=>'credential-cleanup', 'actor'=>$actor]);
            if (($cleanup['saved'] ?? false) === true)
                $state = BackendSetup::provider_control(['action'=>'status', 'actor'=>$actor] + $context);
        }
        $notice = sanitize_key(wp_unslash($_GET['provider_notice'] ?? ''));
        echo '<section class="tcrc-dash-panel"><h2>Provider connections '; settings_help('provider-connection','Provider connections'); echo '</h2>';
        if ($notice !== '') echo '<p role="status">'.esc_html(self::message($notice)).'</p>';
        if (!isset($state['revision'])) {
            echo '<p>Accounting status unavailable. Check the matched backend under Backend setup.</p></section>';
            return;
        }
        if (empty($state['paused'])) {
            self::form('pause');
            submit_button('Pause research','secondary','submit',false);
            echo '</form>';
        }
        $revision = ['revision'=>$state['revision']];
        $apiReady = !empty($state['api_ready']);
        echo '<p><strong'.($apiReady?' style="color:#176434"':'').'>API connections · '.
             ($apiReady?'Verified':'Verification needed').'</strong></p>';
        if (!SetupWizard::configured($state))
            echo '<p><a href="'.esc_url(SetupWizard::url()).'">Resume the setup guide</a> for the next step.</p>';
        $configuration_problem=$prerequisite ?? $state['configuration_problem'] ?? null;
        if (is_string($configuration_problem) &&
            !in_array($configuration_problem,['openai_answer_model_unavailable','openai_evidence_model_unavailable'],true))
            echo '<p>'.esc_html(self::message($configuration_problem)).'</p>';
        if (in_array($state['configuration_problem'] ?? '', ['local_embedding_index_unavailable','openai_embedding_index_unavailable'], true))
            echo '<p><a href="'.esc_url(DocumentIntakeAdmin::url(DocumentIntakeAdmin::index_location())).'">Review library index</a></p>';
        $editable = $state['paused'] && !$state['fault'] && !$state['outstanding'];
        $label = match (true) {
            $state['fault'] => 'Reconciliation required',
            $state['paused'] && $state['outstanding'] > 0 => 'Draining',
            $state['enabled'] => 'Enabled',
            !$state['paused'] && !empty($state['execution_problem']) && !empty($state['configuration_ready']) => 'Blocked',
            !$state['paused'] => 'Activation needs review',
            $state['ready'] => 'Paused · Ready to enable',
            default => 'Paused',
        };
        echo '<p><strong>Research execution · '.esc_html($label).'</strong> · '.(int)$state['outstanding'].' outstanding ';
        settings_help('research-execution-allowance', 'Research execution');
        echo '</p>';
        $quote = $state['reservation'] ?? null;
        if (is_array($quote)) {
            $tokens = $quote['available_tokens'] === null ? 'Unlimited' : number_format_i18n($quote['available_tokens']);
            echo '<p>Available '.esc_html(UsageAdmin::format_money($quote['available_cost'])).' and '.
                esc_html($tokens).' tokens. Maximum Fast reservation ';
            settings_help('research-reservation','Maximum Ask reservation');
            echo ' '.
                esc_html(UsageAdmin::format_money($quote['cost'])).' and '.esc_html(number_format_i18n($quote['tokens'])).' tokens.</p>';
        }
        if (is_string($state['execution_problem'] ?? null)) {
            $problem = $state['execution_problem'];
            if (in_array($problem, self::FUNDING_ERRORS, true)) {
                $providers = implode(', ', $state['required_funding'] ?? []);
                echo '<p>'.esc_html('Funding authorization is required for the selected configuration ('.$providers.').').
                    ' <a href="'.esc_url(dashboard_url('limits').'#provider-funding').'">Review provider funding</a></p>';
                if (str_starts_with($problem, 'funding_')) echo '<p>'.esc_html(self::message($problem)).'</p>';
            } else echo '<p>'.esc_html(self::message($problem)).'</p>';
        }
        self::render_enable($state);
        if ($state['interrupted']) {
            self::form('recover');
            submit_button('Recover interrupted accounting', 'secondary', 'submit', false);
            settings_help('recover-accounting', 'Recover interrupted accounting');
            echo '</form>';
        }
        self::connection_forms($state,false);
        self::answer_model_setup($state);
        echo '</section>';
    }
}
