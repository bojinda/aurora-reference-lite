<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;
require_once __DIR__.'/SettingsHelp.php';

function dashboard_tab(): string {
    $tab = is_string($_GET['tab'] ?? null) ? wp_unslash($_GET['tab']) : '';
    $section = wp_unslash($_GET['section'] ?? null);
    return match ($tab) {
        'documents' => 'documents',
        'usage' => $section === 'limits' ? 'limits' : 'usage',
        'settings' => in_array($section,['answers','modes','website'],true) ? $section : 'providers',
        'answers','providers','modes','website','limits' => $tab,
        'live' => 'limits',
        'backend','maintenance' => 'maintenance',
        default => 'ask',
    };
}
function dashboard_url(string $tab): string {
    $args = match ($tab) {
        'documents' => ['page'=>DocumentIntakeAdmin::SLUG],
        'ask' => ['tab'=>'research'],
        'limits' => ['tab'=>'usage','section'=>'limits'],
        'providers','answers','modes','website' => ['tab'=>'settings','section'=>$tab],
        default => ['tab'=>$tab],
    };
    return add_query_arg($args+['page'=>'tcrc-contract-assistant'],admin_url('admin.php'));
}
function dashboard_links(array $tabs, string $active, string $label): void { ?>
    <nav class="nav-tab-wrapper tcrc-dash-tabs" aria-label="<?php echo esc_attr($label); ?>">
    <?php foreach($tabs as $key=>$name): ?>
        <a class="nav-tab <?php echo $active===$key?'nav-tab-active':''; ?>" href="<?php echo esc_url(dashboard_url($key)); ?>" <?php if($active===$key)echo 'aria-current="page"'; ?>><?php echo esc_html($name); ?></a>
    <?php endforeach; ?></nav>
<?php }
function dashboard_navigation(string $tab): void {
    $settings=['providers'=>'OpenAI connection','modes'=>'Research modes','website'=>'Website assistant','answers'=>'Research instructions'];
    $usage=['usage'=>'Recorded usage','limits'=>'Spending and query limits'];
    $principal=isset($settings[$tab])?'providers':(isset($usage[$tab])?'usage':$tab);
    dashboard_links(['ask'=>'Research','documents'=>'Documents','usage'=>'Usage','providers'=>'Settings',
        'maintenance'=>'Maintenance'],$principal,'Aurora Reference');
    if (isset($settings[$tab])) dashboard_links($settings,$tab,'Settings sections');
    if (isset($usage[$tab])) dashboard_links($usage,$tab,'Usage sections');
}
add_action('admin_enqueue_scripts',static function($hook){
    if (!manage()) return;
    $guided=SetupWizard::is_request();
    $page=wp_unslash($_GET['page']??null);
    $base=plugin_dir_url(dirname(__DIR__).'/aurora-reference.php');
    if ($guided) wp_enqueue_style('aurora-setup',$base.'assets/setup.css',[],ui_asset_version('setup.css'));
    if (!local_ui()) return;
    if(in_array($page,['tcrc-contract-assistant','tcrc-document-intake'],true))
        wp_enqueue_script('tcrc-admin-scroll',plugin_dir_url(dirname(__DIR__).'/aurora-reference.php').'assets/admin-scroll.js',[],ui_asset_version('admin-scroll.js'),true);
    $documents = $page === DocumentIntakeAdmin::SLUG ||
        ($page === 'tcrc-contract-assistant' && dashboard_tab()==='documents');
    if ($guided || $documents) {
        if (DocumentIntakeAdmin::allowed()) {
            wp_enqueue_script('tcrc-document-workflow',$base.'assets/document-workflow.js',[],ui_asset_version('document-workflow.js'),true);
        }
        wp_enqueue_style('tcrc-document-outline',$base.'assets/document-outline.css',[],ui_asset_version('document-outline.css'));
        wp_enqueue_script('tcrc-document-outline',$base.'assets/document-outline.js',[],ui_asset_version('document-outline.js'),true);
    }
    if ($page!=='tcrc-document-intake' && $hook!=='toplevel_page_tcrc-contract-assistant')return;
    if ($hook==='toplevel_page_tcrc-contract-assistant' && !$guided && dashboard_tab()==='ask' && research_interface_allowed()) ui_assets();
    if (dashboard_tab()==='maintenance') {
        if (maintenance_section()==='migration')
            wp_enqueue_script('tcrc-private-migration',$base.'assets/private-migration.js',[],ui_asset_version('private-migration.js'),true);
    }
    settings_help_assets();
    wp_enqueue_style('tcrc-ca-dashboard',$base.'assets/dashboard.css',[],ui_asset_version('dashboard.css'));
    wp_enqueue_script('tcrc-ca-dashboard',$base.'assets/dashboard.js',[],ui_asset_version('dashboard.js'),true);
});
function dashboard_panel(string $tab): void {
    if ($tab === 'website') { WebsiteSettings::render(); return; }
    if ($tab === 'modes') { ResearchModes::render_default(); return; }
    if ($tab === 'providers') { ManagedProviderAdmin::render(); return; }
    if($tab==='answers'){render_answer_policy();return;}
    if($tab==='limits'){
        ManagedProviderAdmin::render_migration_accounting('limits');
        render_live_controls();return;
    }
    if($tab==='maintenance'){render_maintenance();return;}
    render_live_usage();
}
function maintenance_url(string $section): string {
    return add_query_arg('maintenance_section',$section,dashboard_url('maintenance'));
}
function maintenance_section(): string {
    return wp_unslash($_GET['maintenance_section']??null)==='migration' ? 'migration' : 'backend';
}
function render_maintenance(): void {
    if (!local_ui() || !manage()) return;
    $section=maintenance_section();
    $tabs=['backend'=>'Backend & updates','migration'=>'Backup & migration'];
    ?>
    <nav class="nav-tab-wrapper tcrc-dash-tabs" aria-label="Maintenance sections">
        <?php foreach ($tabs as $key=>$label): ?>
            <a class="nav-tab<?php echo $section===$key?' nav-tab-active':''; ?>" href="<?php echo esc_url(maintenance_url($key)); ?>"
                <?php if ($section===$key) echo 'aria-current="page"'; ?>><?php echo esc_html($label); ?></a>
        <?php endforeach; ?>
    </nav>
    <?php
    if ($section==='migration') { MigrationAdmin::render(); ManagedProviderAdmin::render_migration_accounting('migration'); return; }
    echo '<p><a href="'.esc_url(SetupWizard::url()).'">Open setup guide</a></p>';
    BackendSetup::render();
}
function dash_metric(string $name,string $value,string $note='',string $help=''): void { ?>
    <div class="tcrc-dash-metric"><span><?php echo esc_html($name); ?><?php if ($help !== '') settings_help($help, $name); ?></span><strong><?php echo esc_html($value); ?></strong><?php if($note!==''): ?><small><?php echo esc_html($note); ?></small><?php endif; ?></div>
<?php }
