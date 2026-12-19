<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

final class ResearchModes {
    public const DEFAULT = 'fast';
    private const OPTION = 'aurora_reference_research_default';
    public const OVERRIDE = 'aurora_reference_research_override';
    private const ACTION = 'aurora_reference_save_research_default';
    private const ARMS = ['fast'=>'A', 'evidence-first'=>'B', 'economy'=>'C'];

    public static function options(): array {
        return [
            'fast'=>['Fast', 'Prioritizes response speed using fewer processing stages.'],
            'evidence-first'=>['Evidence-first', 'Prioritizes relevant evidence without a final evidence-reduction pass.'],
            'economy'=>['Economy', 'Reduces unnecessary evidence to help lower AI usage costs, but may take longer.'],
        ];
    }

    public static function valid($mode): bool {
        return is_string($mode) && isset(self::ARMS[$mode]);
    }

    public static function site_default(): string {
        $mode = get_option(self::OPTION, self::DEFAULT);
        return self::valid($mode) ? $mode : self::DEFAULT;
    }

    public static function override_allowed(\WP_REST_Request $request): bool {
        $nonce = $request->get_header('X-Aurora-Research-Override');
        return $nonce !== null && manage() && (bool)wp_verify_nonce($nonce, self::OVERRIDE);
    }

    public static function settings(string $mode): array {
        if (!self::valid($mode)) throw new \InvalidArgumentException('Unknown research mode.');
        static $frozen;
        $frozen ??= json_decode(file_get_contents(dirname(__DIR__).'/resources/research-modes.json'),
                                true, 16, JSON_THROW_ON_ERROR);
        $configuration = array_merge($frozen['common'], $frozen['arms'][self::ARMS[$mode]]);
        return $frozen['indexed'] + ['research_mode'=>$mode, 'configuration'=>$configuration];
    }

    public static function render_help(): void {
        settings_help('research-modes', 'Research modes', array_column(self::options(), 1, 0));
    }

    public static function render_default(): void {
        $default = self::site_default();
        $options = self::options();
        ?>
        <section class="tcrc-dash-panel">
            <h2>Installation-wide research mode</h2>
            <?php if (wp_unslash($_GET['research_default']??null)==='saved'): ?><p role="status">Research default saved.</p><?php endif; ?>
            <p>The website assistant uses this mode for every new question. The administrator Research workspace starts here and can choose a different mode per question.</p>
            <form method="post" action="<?php echo esc_url(admin_url('admin-post.php')); ?>">
                <?php wp_nonce_field(self::ACTION); ?>
                <input type="hidden" name="action" value="<?php echo esc_attr(self::ACTION); ?>">
                <label for="aurora-research-default">Default mode</label>
                <select id="aurora-research-default" name="research_mode" aria-describedby="aurora-research-default-description">
                    <?php foreach ($options as $mode=>[$label,$description]): ?>
                    <option value="<?php echo esc_attr($mode); ?>" data-description="<?php echo esc_attr($description); ?>"
                        <?php selected($default,$mode); ?>><?php echo esc_html($label); ?></option>
                    <?php endforeach; ?>
                </select>
                <?php self::render_help(); ?>
                <p id="aurora-research-default-description" aria-live="polite"><?php echo esc_html($options[$default][1]); ?></p>
                <?php submit_button('Save default mode'); ?>
            </form>
        </section>
        <?php
    }

    public static function save_default(): void {
        if (!BackendSetup::site() || !manage() || wp_unslash($_SERVER['REQUEST_METHOD']??'')!=='POST')
            wp_die('Access denied.','',['response'=>403]);
        check_admin_referer(self::ACTION);
        $mode = wp_unslash($_POST['research_mode']??null);
        if (!self::valid($mode)) wp_die('Choose a research mode.','',['response'=>400]);
        update_option(self::OPTION,$mode);
        if (self::site_default()!==$mode) wp_die('The research default could not be saved.','',['response'=>500]);
        wp_safe_redirect(add_query_arg('research_default','saved',dashboard_url('modes')),303);
        exit;
    }
}
add_action('admin_post_aurora_reference_save_research_default',[ResearchModes::class,'save_default']);
