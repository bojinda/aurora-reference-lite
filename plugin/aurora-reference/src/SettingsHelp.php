<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

function settings_help_assets(): void {
    $base = plugin_dir_url(dirname(__DIR__).'/aurora-reference.php');
    wp_enqueue_style('aurora-settings-help', $base.'assets/settings-help.css', [], ui_asset_version('settings-help.css'));
    wp_enqueue_script('aurora-settings-help', $base.'assets/settings-help.js', [], ui_asset_version('settings-help.js'), true);
}

function settings_help(string $setting, string $label, ?array $copy = null): void {
    static $catalogue = null, $sequence = 0;
    if ($catalogue === null) {
        $path = dirname(__DIR__) . '/assets/settings-help.json';
        $catalogue = \is_readable($path) ? json_decode((string)\file_get_contents($path), true) : [];
        $catalogue ??= [];
    }
    $copy ??= $catalogue['research'][$setting] ?? $catalogue['wordpress'][$setting] ?? null;
    if ($copy === null) return;
    $id = 'tcrc-setting-help-' . ++$sequence;
    ?>
    <span class="tcrc-setting-help">
        <button type="button" class="tcrc-setting-help-trigger" aria-label="<?php echo esc_attr('Help for ' . $label); ?>"
            aria-controls="<?php echo esc_attr($id); ?>" aria-expanded="false" data-setting-help="<?php echo esc_attr($setting); ?>">
            <span aria-hidden="true">i</span>
        </button>
        <span id="<?php echo esc_attr($id); ?>" class="tcrc-setting-help-panel" role="region"
            aria-label="<?php echo esc_attr($label); ?>" tabindex="0" hidden>
            <?php foreach ((array)$copy as $heading=>$body): ?>
                <span class="tcrc-setting-help-text"><?php if (is_string($heading)): ?><strong><?php echo esc_html($heading); ?></strong> <?php endif; ?><?php echo esc_html($body); ?></span>
            <?php endforeach; ?>
        </span>
    </span>
    <?php
}

function setting_label(string $setting, string $label, string $input_id): void {
    echo '<span class="tcrc-help-label"><label for="'.esc_attr($input_id).'">'.esc_html($label).'</label> ';
    settings_help($setting, $label);
    echo '</span>';
}
