<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

final class WebsiteSettings {
    public const OPTION = 'aurora_reference_website';
    public const SHORTCODE = 'aurora_reference';
    private const ACTION = 'aurora_reference_website_settings';
    private const PLACEMENTS = [
        'none' => 'No website placement',
        'page' => 'Dedicated assistant page',
        'widget' => 'Floating assistant widget',
        'both' => 'Page and floating widget',
    ];
    private const AUDIENCES = [
        'administrators' => 'Administrators only',
        'registered' => 'Signed-in WordPress users',
        'everyone' => 'Everyone',
    ];

    public static function current(): array {
        $saved = get_option(self::OPTION);
        if (is_array($saved) && is_string($saved['placement'] ?? null) &&
            is_string($saved['audience'] ?? null) && isset(self::PLACEMENTS[$saved['placement']], self::AUDIENCES[$saved['audience']])) {
            if ($saved['audience'] !== 'everyone' || (is_string($saved['guest_epoch'] ?? null) &&
                preg_match('/\A[a-f0-9]{32}\z/D', $saved['guest_epoch']))) return $saved;
        }
        return ['placement' => 'none', 'audience' => 'administrators'];
    }

    public static function placement(string $kind): bool {
        return in_array(self::current()['placement'], [$kind, 'both'], true);
    }

    public static function registered(): bool {
        $settings = self::current();
        return $settings['placement'] !== 'none' && in_array($settings['audience'], ['registered','everyone'], true);
    }

    public static function guests(): bool {
        $settings = self::current();
        return $settings['placement'] !== 'none' && $settings['audience'] === 'everyone';
    }

    public static function save(): void {
        if (!BackendSetup::site() || !manage() || wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')
            wp_die('Access denied.', '', ['response' => 403]);
        check_admin_referer(self::ACTION);
        $placement = wp_unslash($_POST['placement'] ?? null);
        $audience = wp_unslash($_POST['audience'] ?? null);
        if (!is_string($placement) || !is_string($audience) || !isset(self::PLACEMENTS[$placement], self::AUDIENCES[$audience]))
            wp_die('Choose a supported website placement and audience.', '', ['response' => 400]);
        $next = ['placement' => $placement, 'audience' => $placement === 'none' ? 'administrators' : $audience];
        if ($next['audience'] === 'everyone') {
            $current = self::current();
            $next['guest_epoch'] = $current['placement'] === $placement && $current['audience'] === 'everyone'
                ? $current['guest_epoch'] : bin2hex(random_bytes(16));
        }
        update_option(self::OPTION, $next, false);
        if (self::current() !== $next)
            wp_die('Could not save the website settings.', '', ['response' => 500]);
        wp_safe_redirect(add_query_arg('website_saved', '1', dashboard_url('website')), 303);
        exit;
    }

    public static function guidance(): void {
        ?>
        <p>Add a Shortcode block to a WordPress page and enter <code>[<?php echo esc_html(self::SHORTCODE); ?>]</code>. Publish the page when it is ready. The floating widget is hidden on pages that contain the assistant.</p>
        <?php
    }

    public static function render(): void {
        $current = self::current();
        ?>
        <section class="tcrc-dash-panel">
            <h2>Website assistant</h2>
            <?php if (wp_unslash($_GET['website_saved'] ?? null) === '1'): ?><p role="status">Website settings saved.</p><?php endif; ?>
            <p>Website access is optional. All authorized users research the same published library and share this installation’s spending and query limits.</p>
            <form method="post" action="<?php echo esc_url(admin_url('admin-post.php')); ?>">
                <?php wp_nonce_field(self::ACTION); ?>
                <input type="hidden" name="action" value="<?php echo esc_attr(self::ACTION); ?>">
                <p><label for="aurora-placement">Website placement</label>
                    <select id="aurora-placement" name="placement">
                        <?php foreach (self::PLACEMENTS as $value => $label): ?>
                            <option value="<?php echo esc_attr($value); ?>" <?php selected($current['placement'], $value); ?>><?php echo esc_html($label); ?></option>
                        <?php endforeach; ?>
                    </select>
                </p>
                <p><label for="aurora-audience">Who can use the website assistant?</label>
                    <select id="aurora-audience" name="audience" aria-describedby="aurora-website-access">
                        <?php foreach (self::AUDIENCES as $value => $label): ?>
                            <option value="<?php echo esc_attr($value); ?>" <?php selected($current['audience'], $value); ?>><?php echo esc_html($label); ?></option>
                        <?php endforeach; ?>
                    </select>
                </p>
                <p id="aurora-website-access">The selected audience can read the shared published library and cited originals. Choose Everyone to include visitors without a WordPress account. Visitors share the site limits and have automatic request protection. Review every published document before opening access.</p>
                <?php submit_button('Save website settings'); ?>
            </form>
            <?php self::guidance(); ?>
        </section>
        <?php
    }
}
add_action('admin_post_aurora_reference_website_settings', [WebsiteSettings::class, 'save']);
