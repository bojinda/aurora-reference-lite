<?php
/**
 * Plugin Name: Aurora Reference Lite
 * Description: Research a published document library with verified citations in WordPress.
 * Version: 0.9.30
 * Requires at least: 6.5
 * Requires PHP: 8.2
 * Author: Aurora Home Systems
 * Author URI: https://aurorahomesystems.ca/
 * License: GPL-3.0-or-later
 * License URI: https://www.gnu.org/licenses/gpl-3.0.html
 * Copyright: Jordan (original application code)
 * TCRC Contract Assistant is the historical predecessor. See NOTICE.txt for licensing.
 */
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;
if (is_file(__DIR__.'/backend-release.php')) require_once __DIR__.'/backend-release.php';
require_once __DIR__ . '/src/BackendSetup.php';
require_once __DIR__ . '/src/MigrationAdmin.php';
require_once __DIR__ . '/src/Policy.php';
require_once __DIR__ . '/src/WebsiteSettings.php';
require_once __DIR__ . '/src/GuestResearch.php';
require_once __DIR__ . '/src/ScopePolicy.php';
require_once __DIR__ . '/src/SourceSelection.php';
require_once __DIR__ . '/src/InputFilters.php';
require_once __DIR__ . '/src/ResearchDate.php';
require_once __DIR__ . '/src/Planning.php';

const API = 'tcrc-ca/v1';

function activate($network_wide): void {
    if ($network_wide || is_multisite() || !BackendSetup::packaged()) {
        wp_die('Install the built single-site Aurora package.');
    }
    $original = get_option(Organization::OPTION, null);
    $scope = get_option(ScopePolicy::OPTION, null);
    $context = get_option(ResearchDate::OPTION, null);
    $profile = Organization::read($original);
    if ($original !== null && ($profile === null || ScopePolicy::read($scope,$profile,$original) === null || !ResearchDate::valid($context))) {
        wp_die('Existing configuration requires explicit migration or repair.');
    }
    if ($original === null && ($scope !== null || $context !== null)) wp_die('Unexpected partial configuration.');
    if ($original === null) {
        $defaults=library_defaults();
        if (!get_role(Policy::ADMIN)) wp_die('Administrator role missing.');
        get_role(Policy::ADMIN)->add_cap(Policy::MANAGE);
        if (persist_draft_option(Organization::OPTION, null, $defaults[Organization::OPTION]) !== 'saved' ||
            !add_option(ScopePolicy::OPTION, $defaults[ScopePolicy::OPTION], '', false) ||
            !add_option(ResearchDate::OPTION, ResearchDate::defaults(), '', false)) wp_die('Could not initialize assistant settings.');
    }
}
register_activation_hook(__FILE__, __NAMESPACE__ . '\\activate');

function deactivate(): void {
    if (BackendSetup::packaged()) wp_clear_scheduled_hook(BackendSetup::WORK);
}
register_deactivation_hook(__FILE__, __NAMESPACE__ . '\\deactivate');

function organization(): ?array {
    return Organization::read(get_option(Organization::OPTION,null));
}
function facts_for_user(\WP_User $u): array {
    return [
        'user_id'=>(int)$u->ID, 'roles'=>array_values($u->roles),
        'administrator'=>Policy::administrator($u),
        'registered'=>$u->exists() && WebsiteSettings::registered(),
        'managed_site'=>BackendSetup::site(),
    ];
}
function facts(): array {
    if (is_user_logged_in()) return facts_for_user(wp_get_current_user());
    $guest = GuestResearch::id();
    return ['user_id'=>$guest, 'roles'=>['guest'], 'guest'=>$guest < 0, 'managed_site'=>BackendSetup::site()];
}
function authorize(string $mode) {
    if (research_account() === 0) return new \WP_Error('tcrc_ca_login_required', 'Sign in to continue.', ['status' => 401]);
    if (!Policy::permits(facts(), $mode) || !available_collections(facts())) return new \WP_Error('tcrc_ca_forbidden', 'Research access is not available for this account.', ['status' => 403]);
    return true;
}
function manage(): bool {
    return Policy::administrator(wp_get_current_user());
}

// Retain v1 wire field "agreement" for compatibility; IDs are generic collection scopes.
function agreements(): array { return organization()['collections'] ?? []; }
function request_payload(\WP_REST_Request $r, bool $screen_question = true) {
    if (!$r->is_json_content_type()) return new \WP_Error('tcrc_ca_invalid_request', 'Send a JSON request.', ['status' => 400]);
    $p = $r->get_json_params();
    if (!is_array($p) || count($p) < 3 || count($p) > 4 ||
        array_diff(array_keys($p), ['mode', 'agreement', 'source_scope', 'question', 'context']) || !is_string($p['mode'] ?? null) ||
        $p['mode'] !== 'standard' ||
        !SourceSelection::valid($p) ||
        !is_string($p['question'] ?? null) || trim($p['question']) === '' || strlen($p['question']) > 4000) {
        return new \WP_Error('tcrc_ca_invalid_request', 'Choose library documents and enter a question of at most 4,000 bytes.', ['status' => 400]);
    }
    if($screen_question){
        $refusal=InputFilters::refusal($p['question'],InputFilters::current());
        if($refusal!==null)return new \WP_Error('tcrc_ca_research_question',$refusal,['status'=>400]);
    }
    $config = research_date_config();
    if ($config === null) return new \WP_Error('tcrc_ca_context_unavailable', 'Research context settings are unavailable. Contact an administrator.', ['status' => 503]);
    // Older clients can omit context. Omission always means unspecified, without
    // inferring a craft, qualification or agreement from identity or site roles.
    if (array_key_exists('context', $p) && !is_array($p['context'])) {
        return new \WP_Error('tcrc_ca_invalid_context', 'Enter a valid research date.', ['status' => 400]);
    }
    if (is_array($p['context'] ?? null) && is_string($p['context']['revision'] ?? null) &&
        preg_match('/^[a-f0-9]{64}$/D', $p['context']['revision']) &&
        $p['context']['revision'] !== ResearchDate::revision($config)) {
        return new \WP_Error('tcrc_ca_context_changed', 'Research context settings changed. Refresh this page before asking again.', ['status' => 409]);
    }
    $context = ResearchDate::normalize($p['context'] ?? null, $config);
    if ($context === null) return new \WP_Error('tcrc_ca_invalid_context', 'Enter a valid research date.', ['status' => 400]);
    $p['context'] = $context;
    return $p;
}
function research_permission(\WP_REST_Request $r, bool $screen_question = true) {
    $base = authorize('standard');
    if (is_wp_error($base)) return $base;
    $p = request_payload($r,$screen_question);
    if (is_wp_error($p)) return $p;
    $mode = authorize($p['mode']);
    if (is_wp_error($mode)) return $mode;
    if (!SourceSelection::permits($p, available_collections(facts()))) return new \WP_Error('tcrc_ca_forbidden','Research access is not available for this collection.',['status'=>403]);
    return true;
}
function register_routes(): void {
    register_rest_route(API, '/guest-session', [
        'methods'=>\WP_REST_Server::CREATABLE,
        'permission_callback'=>'__return_true',
        'callback'=>[GuestResearch::class, 'bootstrap'],
    ]);
    register_rest_route(API, '/query-status', [
        'methods'=>\WP_REST_Server::READABLE,
        'permission_callback'=>__NAMESPACE__ . '\\authorize_research_request',
        'callback'=>static function () {
            $allowed=authorize('standard');
            if (is_wp_error($allowed)) return $allowed;
            $result=BackendSetup::provider_control(['action'=>'query-status','actor'=>research_account()]);
            return isset($result['review_required']) ? rest_ensure_response($result) : preview_unavailable();
        },
    ]);
    register_rest_route(API, '/library-documents', [
        'methods'=>\WP_REST_Server::READABLE,
        'permission_callback'=>__NAMESPACE__ . '\\authorize_research_request',
        'callback'=>static function (\WP_REST_Request $request) {
            $page=$request->get_param('library_page')??'1';
            if (!is_string($page) || !preg_match('/^[1-9][0-9]{0,4}$/D',$page))
                return new \WP_Error('tcrc_ca_invalid_page','Invalid library page.',['status'=>400]);
            $result=DocumentIntakeAdmin::library_page((int)$page);
            if ($result===null) return preview_unavailable();
            $result['documents']=array_map(static fn($row)=>array_intersect_key($row,['document'=>true,'title'=>true]),$result['documents']);
            return rest_ensure_response($result);
        },
    ]);
    register_rest_route(API, '/session', [
        'methods' => \WP_REST_Server::READABLE,
        'permission_callback' => __NAMESPACE__ . '\\authorize_research_request',
        'callback' => static function (\WP_REST_Request $request) {
            $base = authorize('standard');
            if (is_wp_error($base)) return $base;
            $context = research_date_config();
            if ($context === null) return new \WP_Error('tcrc_ca_context_unavailable', 'Research context settings are unavailable. Contact an administrator.', ['status' => 503]);
            $response = static function (array $data, string $availability = 'available') {
                $token = research_session();
                $collections = array_column($data['agreements'], 'id');
                sort($collections, SORT_STRING);
                // A comparison value for this browser history only. It cannot authenticate a request.
                $data['conversation_binding'] = $token === '' ? null : hash_hmac('sha256', serialize([
                    'tcrc-ca-conversation-v1', home_url(), research_account(), $token,
                    $collections, $data['modes'], !empty($data['published_research']),
                ]), wp_salt('auth'));
                if ($availability === 'available') return rest_ensure_response($data);
                // Current authorization was verified even when new paid work is unavailable.
                if (in_array($availability, ['personal', 'organization'], true))
                    return new \WP_Error('tcrc_ca_research_limit', 'Research limit reached.',
                        ['status'=>429, 'limit_scope'=>$availability, 'conversation_session'=>$data]);
                return new \WP_Error('tcrc_ca_evidence_unavailable', 'The assistant is temporarily unavailable. Please try again later.',
                    ['status'=>503, 'conversation_session'=>$data]);
            };
            $collections = PublishedResearch::collections(available_collections(facts()));
            if (BackendSetup::config() === null || !$collections) return preview_unavailable();
            $data = ['modes'=>['standard'],'agreements'=>$collections,
                'published_research'=>true,'context_schema'=>ResearchDate::public_schema($context)];
            // The administrator workspace can still open to try another qualified mode.
            $mode=ResearchModes::override_allowed($request) ? ResearchModes::DEFAULT : ResearchModes::site_default();
            $availability=HostedResearch::availability($collections,$mode,$issue);
            return $response($data + ['provider'=>'openai','live_research'=>true,'research_issue'=>manage() ? $issue : null],
                $availability);
        },
    ]);
    register_rest_route(API, '/evidence', [
        'methods' => \WP_REST_Server::CREATABLE,
        'permission_callback' => static function (\WP_REST_Request $request) {
            $allowed = authorize_research_request($request);
            return is_wp_error($allowed) ? $allowed : research_permission($request);
        },
        'callback' => [PublishedResearch::class, 'preview'],
    ]);
    register_rest_route(API, '/citation', [
        'methods' => \WP_REST_Server::CREATABLE,
        'permission_callback' => __NAMESPACE__ . '\\authorize_research_request',
        'callback' => __NAMESPACE__ . '\\citation_reopen',
    ]);
    register_rest_route(API, '/research', [
        'methods' => \WP_REST_Server::CREATABLE,
        'permission_callback' => [ProfileResearch::class, 'permission'],
        'callback' => [ProfileResearch::class, 'handle'],
    ]);
    if (HostedResearch::enabled()) {
        register_rest_route(API, '/research-poll', [
            'methods' => \WP_REST_Server::CREATABLE,
            'permission_callback' => __NAMESPACE__ . '\\authorize_research_request',
            'callback' => [HostedResearch::class, 'poll'],
        ]);
    }
}
add_action('rest_api_init', __NAMESPACE__ . '\\register_routes');
add_filter('rest_post_dispatch', static function ($response, $server, $request) {
    if (str_starts_with($request->get_route(), '/' . API . '/')) {
        $response->header('Cache-Control', 'private, no-store, max-age=0');
    }
    return $response;
}, 10, 3);

add_action('admin_init', static function (): void {
    if (!function_exists('wp_add_privacy_policy_content')) {
        return;
    }

    wp_add_privacy_policy_content(
        __('Aurora Reference Lite', 'aurora-reference'),
        '<p>' . esc_html__('Aurora Reference stores documents, published excerpts, indexes, settings and usage records within this website’s installation. Aurora Home Systems does not receive this information through the plugin or operate an intermediary service.', 'aurora-reference') . '</p>' .
        '<p>' . esc_html__('When the administrator authorizes indexing or AI research, the plugin sends relevant excerpts, questions and research context directly to OpenAI using the administrator’s configured project and credentials. OpenAI processes this information under its applicable terms and privacy policy.', 'aurora-reference') . ' <a href="https://openai.com/policies/privacy-policy/">' . esc_html__('OpenAI privacy policy', 'aurora-reference') . '</a>.</p>' .
        '<p>' . esc_html__('If the administrator enables access for visitors without an account, opening the assistant sets a secure, host-only cookie that expires after eight hours and keeps requests and citation access separate. Short-lived, pseudonymous session and network counters limit bursts locally. The counters do not store raw IP addresses. The assistant keeps conversation history in the browser’s session storage.', 'aurora-reference') . '</p>' .
        '<p>' . esc_html__('Locally stored accounting records use WordPress user IDs for signed-in users and pseudonymous subject identifiers for visitors. These records support usage limits, settlement and recovery.', 'aurora-reference') . '</p>' .
        '<p>' . esc_html__('The site administrator controls access, backups, retention and deletion within the installation. Contact the site administrator with questions about information processed through the assistant.', 'aurora-reference') . '</p>'
    );
});

add_action('admin_menu', static function () {
    $retry = !manage();
    if ($retry && !BackendSetup::can_retry_removal()) return;
    $title='Aurora Reference';
    $callback = $retry ? [BackendSetup::class, 'render_removal_retry'] : __NAMESPACE__ . '\\admin_page';
    add_menu_page($title, $title, $retry ? 'manage_options' : Policy::MANAGE,
        'tcrc-contract-assistant', $callback, 'dashicons-book-alt', 58);
});
require_once __DIR__ . '/src/Interface.php';

require_once __DIR__ . '/src/Dashboard.php';
require_once __DIR__ . '/src/SetupWizard.php';

require_once __DIR__ . '/src/LibraryScope.php';

require_once __DIR__ . '/src/UsageAdmin.php';

require_once __DIR__ . '/src/LiveAdmin.php';

require_once __DIR__ . '/src/ModelAdmin.php';

require_once __DIR__ . '/src/AnswerPolicy.php';
require_once __DIR__ . '/src/AnswerAdmin.php';
require_once __DIR__ . '/src/DocumentIntakeAdmin.php';
require_once __DIR__ . '/src/ResearchModes.php';
require_once __DIR__ . '/src/PublishedResearch.php';
require_once __DIR__ . '/src/ProblemReports.php';
require_once __DIR__ . '/src/ManagedProviderAdmin.php';

if (BackendSetup::packaged()) {
    require_once __DIR__ . '/src/HostedResearch.php';
    require_once __DIR__ . '/src/ProfileResearchBrowser.php';
    require_once __DIR__ . '/src/SettingsProfile.php';
    add_action('admin_post_'.ManagedProviderAdmin::ACTION, [ManagedProviderAdmin::class, 'handle']);
}
