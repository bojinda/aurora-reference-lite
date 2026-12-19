<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;
require_once __DIR__.'/SettingsHelp.php';

const UI_VERSION = '0.9.5';

// Bind distributed assets to the matched application release. Source
// checkouts use the asset contents so edits also get fresh URLs.
function ui_asset_version(string $asset): string {
    if (defined('TCRC_CA_BACKEND_RELEASE')) return TCRC_CA_BACKEND_RELEASE;
    $digest = hash_file('sha256', dirname(__DIR__).'/assets/'.$asset);
    return $digest === false ? UI_VERSION : $digest;
}


// Keep administration and protected research independent. This build is local only.
function local_ui(): bool {
    return BackendSetup::site();
}

function ui_assets(): void {
    $base = plugin_dir_url(dirname(__DIR__) . '/aurora-reference.php');
    settings_help_assets();
    wp_enqueue_style('tcrc-ca-ui', $base . 'assets/research.css', [], ui_asset_version('research.css'));
    wp_enqueue_script('tcrc-ca-ui', $base . 'assets/research.js', [], ui_asset_version('research.js'), true);
}
function research_page_requested(): bool {
    $page = get_queried_object();
    return WebsiteSettings::placement('page') && is_singular() && $page instanceof \WP_Post &&
        has_shortcode($page->post_content, WebsiteSettings::SHORTCODE);
}

function research_launcher_available(): bool {
    return local_ui() && WebsiteSettings::placement('widget') && !is_feed() && !research_page_requested();
}

add_action('template_redirect', static function (): void {
    if (!local_ui() || (!WebsiteSettings::placement('widget') &&
        !(WebsiteSettings::placement('page') && is_singular()))) return;
    // A rendered assistant can contain a WP REST nonce and a personal default.
    if (!defined('DONOTCACHEPAGE')) define('DONOTCACHEPAGE', true);
    nocache_headers();
    header('Cache-Control: private, no-store, max-age=0', true);
}, 0);

add_action('wp_enqueue_scripts', static function (): void {
    if (research_launcher_available() || research_page_requested()) ui_assets();
});

function website_research_message(bool $floating): void {
    $can_sign_in = !is_user_logged_in() && !WebsiteSettings::guests();
    $return_to = is_singular() ? get_permalink() : home_url('/');
    ?>
    <section class="tcrc-ca" <?php if ($floating): ?>id="tcrc-floating-research" data-ca-website-panel hidden<?php endif; ?> aria-label="Research assistant">
        <header class="tcrc-ca-heading">
            <h2>Aurora Reference</h2>
            <?php if ($floating) render_research_window_controls(); ?>
        </header>
        <div class="tcrc-ca-availability-content">
            <?php if (manage()): echo wp_kses_post(research_availability_guidance()); else: ?>
            <p><?php echo esc_html($can_sign_in ? 'Sign in with an authorized account to use the assistant.' : 'Research is currently unavailable.'); ?></p>
            <?php if ($can_sign_in): ?><p><a href="<?php echo esc_url(wp_login_url($return_to ?: home_url('/'))); ?>">Sign in</a></p><?php endif; ?>
            <?php endif; ?>
        </div>
    </section>
    <?php
}

function research_shortcode(): string {
    static $rendered = false;
    if (!local_ui() || !WebsiteSettings::placement('page') || !is_singular() || is_feed() || $rendered) return '';
    $page = get_queried_object();
    if (!$page instanceof \WP_Post || post_password_required($page)) return '';
    $rendered = true;
    do_action('aurora_reference_page_rendered');
    ui_assets();
    $allowed=research_interface_allowed();
    ob_start();
    try {
        if ($allowed) render_research_interface();
        else website_research_message(false);
        return (string)ob_get_contents();
    } finally { ob_end_clean(); }
}
add_shortcode(WebsiteSettings::SHORTCODE, __NAMESPACE__ . '\research_shortcode');

add_action('wp_footer', static function (): void {
    if (!research_launcher_available() || did_action('aurora_reference_page_rendered')) return;
    ?>
    <div class="tcrc-ca-floating" data-ca-floating hidden>
        <?php
        // Both placements call the same interface and research routes.
        if (research_interface_allowed()) render_research_interface(true);
        else website_research_message(true);
        ?>
        <button class="tcrc-ca-launcher" type="button" aria-expanded="false"
                aria-controls="tcrc-floating-research" data-ca-launch>Ask Aurora</button>
    </div>
    <?php
});

function render_research_window_controls(): void {
    ?>
    <div class="tcrc-ca-window-actions">
        <button type="button" data-ca-minimize aria-label="Close research window">×</button>
    </div>
    <?php
}

function research_interface_allowed(): bool {
    if (!local_ui() || organization() === null || BackendSetup::config() === null) return false;
    if (!is_user_logged_in()) return WebsiteSettings::guests();
    return authorize('standard')===true && PublishedResearch::collections(available_collections(facts()));
}
function research_availability_guidance(): string {
    if (!SetupWizard::configured())
        return '<p>Research needs configuration. <a href="'.esc_url(SetupWizard::url()).'">Resume setup</a></p>';
    return '<p>Research is unavailable. Review the published library in <a href="'.
        esc_url(DocumentIntakeAdmin::url()).'">Documents</a> and check <a href="'.
        esc_url(dashboard_url('providers')).'">Provider connections</a>.</p>';
}

function render_research_interface(bool $floating = false, bool $administrator_workspace = false): void {
    $id = wp_unique_id('tcrc-ca-');
    ?>
    <section class="tcrc-ca" data-tcrc-ca aria-label="Research assistant"
        <?php if ($floating): ?>id="tcrc-floating-research" hidden<?php endif; ?>
        <?php if ($administrator_workspace): ?>
        data-admin-override="<?php echo esc_attr(wp_create_nonce(ResearchModes::OVERRIDE)); ?>"
        <?php endif; ?>
        data-title="Aurora Reference"
        data-session="<?php echo esc_url(rest_url(API . '/session')); ?>"
        data-research="<?php echo esc_url(rest_url(API . '/research')); ?>"
        data-query-status="<?php echo esc_url(rest_url(API . '/query-status')); ?>"
        data-library-documents="<?php echo esc_url(rest_url(API . '/library-documents')); ?>"
        data-research-poll="<?php echo esc_url(rest_url(API . '/research-poll')); ?>"
        data-citation-pdf="<?php echo esc_url(admin_url('admin-post.php')); ?>"
        data-citation="<?php echo esc_url(rest_url(API . '/citation')); ?>"
        <?php if (is_user_logged_in()): ?>
        data-nonce="<?php echo esc_attr(wp_create_nonce('wp_rest')); ?>"
        <?php else: ?>
        data-guest-session="<?php echo esc_url(rest_url(API . '/guest-session')); ?>"
        <?php endif; ?>>
        <?php if ($floating): ?>
            <header class="tcrc-ca-heading"><h2>Aurora Reference</h2><?php render_research_window_controls(); ?></header>
        <?php else: ?>
            <header class="tcrc-ca-heading"><h2>Research your documents</h2></header>
        <?php endif; ?>
        <p class="tcrc-ca-status" data-status role="status" aria-live="polite">Checking research access…</p>
        <noscript><p>JavaScript is required for this research interface.</p></noscript>
            <div class="tcrc-ca-availability-content" data-ca-availability hidden></div>
            <?php foreach(['unavailable','limit'] as $kind): ?>
                <template data-ca-availability-message="<?php echo esc_attr($kind); ?>">
                    <p><?php echo $kind==='limit' ? 'The research limit has been reached.' : 'Research is currently unavailable.'; ?></p>
                    <?php if (manage()):
                        $configured=$kind==='limit' || SetupWizard::configured();
                        $url=$kind==='limit' ? dashboard_url('limits') : ($configured ? dashboard_url('providers') : SetupWizard::url()); ?>
                        <p><a href="<?php echo esc_url($url); ?>"><?php echo $kind==='limit' ? 'Review usage limits' : ($configured ? 'Review provider settings' : 'Resume setup'); ?></a></p>
                    <?php endif; ?>
                </template>
            <?php endforeach; ?>
        <form data-form hidden>
                <div class="tcrc-ca-research-notice" id="<?php echo esc_attr($id . 'privacy'); ?>">
                    <p data-query-summary aria-live="polite"></p>
                    <p data-disclaimer>OpenAI receives your question and the selected excerpts. Leave out confidential personal details.</p>
                </div>
            <?php if ($administrator_workspace): $default = ResearchModes::site_default(); ?>
            <fieldset class="aurora-mode-group">
                <legend>Research mode <?php ResearchModes::render_help(); ?></legend>
                <?php foreach (ResearchModes::options() as $mode=>[$label,$description]): ?>
                    <label class="aurora-mode-option">
                        <input type="radio" name="research_mode" value="<?php echo esc_attr($mode); ?>"
                            data-mode-label="<?php echo esc_attr($label); ?>" <?php checked($default,$mode); ?>>
                        <span><strong><?php echo esc_html($label); ?></strong><small><?php echo esc_html($description); ?></small></span>
                    </label>
                <?php endforeach; ?>
            </fieldset>
            <?php endif; ?>
            <div class="tcrc-ca-transcript" data-transcript role="log" aria-live="polite" aria-label="Research responses">
            </div>
            <label class="tcrc-ca-visually-hidden" for="<?php echo esc_attr($id . 'question'); ?>">Your question</label>
            <textarea id="<?php echo esc_attr($id . 'question'); ?>" aria-describedby="<?php echo esc_attr($id . 'privacy'); ?>" data-question rows="3" maxlength="4000" required placeholder="Ask a question about your document library…"></textarea>
            <div class="tcrc-ca-actions">
                <div class="tcrc-ca-gear-anchor">
                <button type="button" class="tcrc-ca-secondary tcrc-ca-icon" data-ca-settings aria-label="Research options" aria-expanded="false" aria-controls="<?php echo esc_attr($id . 'options'); ?>" title="Research options"><span aria-hidden="true">⚙</span></button>
                <div class="tcrc-ca-options" id="<?php echo esc_attr($id . 'options'); ?>" data-ca-options hidden>
            <h3>Research options</h3>
            <div class="tcrc-ca-fields">
                <div><label for="<?php echo esc_attr($id . 'agreement'); ?>">Documents</label>
                <select id="<?php echo esc_attr($id . 'agreement'); ?>" data-agreement required><option value="@relevant">All relevant documents</option></select>
                <p><button type="button" class="tcrc-ca-secondary" data-doc-previous hidden>Previous documents</button>
                <button type="button" class="tcrc-ca-secondary" data-doc-next hidden>More documents</button>
                <span data-doc-status aria-live="polite"></span></p></div>
            </div>
            <div class="tcrc-ca-context-date" data-context-date-field hidden>
                <label for="<?php echo esc_attr($id . 'context-date'); ?>" data-context-date-label>Date being researched</label>
                <input id="<?php echo esc_attr($id . 'context-date'); ?>" type="date" min="1000-01-01" max="9999-12-31" data-context-date>
            </div>
                </div>
                </div>
                <button type="button" data-clear class="tcrc-ca-secondary tcrc-ca-icon" title="Clear conversation" aria-label="Clear conversation"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3m4 0-1 15H6L5 6m5 4v7m4-7v7"/></svg></button>
                <button type="button" data-save class="tcrc-ca-secondary tcrc-ca-icon" title="Save conversation" aria-label="Save conversation" disabled><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 3h13l4 4v14H3V3zm3 0v6h10V3M7 21v-8h10v8"/></svg></button>
                <button type="submit" data-send class="tcrc-ca-primary">Ask question</button>
            </div>
        </form>

    </section>
    <?php
}
function admin_page(): void {
    if (!manage()) wp_die('Access denied.', '', ['response'=>403]);
    if (SetupWizard::is_request()) { SetupWizard::render(); return; }
    if (!local_ui()) wp_die('Access denied.', '', ['response'=>403]);
    $tab=dashboard_tab();
    if ($tab==='documents') { DocumentIntakeAdmin::render(); return; }
    echo '<div class="wrap tcrc-ca-admin"><h1>Aurora Reference</h1>';
    dashboard_navigation($tab);
    if ($tab==='ask') {
        if (research_interface_allowed()) render_research_interface(false, true);
        else echo '<div class="notice notice-warning">'.wp_kses_post(research_availability_guidance()).'</div>';
    } else dashboard_panel($tab);
    echo '</div>';
}
