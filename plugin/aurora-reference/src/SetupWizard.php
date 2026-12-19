<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

/** Guided views of the existing setup, provider, accounting and document owners. */
final class SetupWizard {
    private const STEPS = [
        'welcome'=>'Welcome', 'hosting'=>'Hosting', 'openai'=>'OpenAI',
        'spending'=>'Spending', 'documents'=>'Documents', 'ready'=>'Ready',
    ];
    private const OPEN = 'aurora_reference_setup_started';
    private static ?string $stage = null;

    public static function is_request(): bool {
        return wp_unslash($_GET['page']??null)==='tcrc-contract-assistant'
            && (wp_unslash($_GET['tab']??null)==='setup' || (!isset($_GET['tab']) && (BackendSetup::fresh_install() || (get_option(self::OPEN)==='1' && !self::configured()))));
    }

    public static function url(?string $stage=null, array $args=[]): string {
        if ($stage!==null) $args=['setup_step'=>$stage]+$args;
        return add_query_arg($args,dashboard_url('setup'));
    }

    public static function rendering(string $stage): bool {
        return self::$stage===$stage;
    }

    public static function posted(string $stage): bool {
        return wp_unslash($_SERVER['REQUEST_METHOD']??null)==='POST' && wp_unslash($_GET['aurora_setup']??null)===$stage;
    }

    public static function post_url(string $stage): string {
        $url=admin_url('admin-post.php');
        return self::rendering($stage) ? add_query_arg('aurora_setup',$stage,$url) : $url;
    }

    public static function return_to(string $stage, string $fallback): string {
        return self::posted($stage) ? self::url($stage) : $fallback;
    }

    public static function document_navigation_fields(): void {
        echo '<input type="hidden" name="page" value="tcrc-contract-assistant">'.
            '<input type="hidden" name="tab" value="setup"><input type="hidden" name="setup_step" value="documents">';
    }

    public static function mark_started(): bool {
        return update_option(self::OPEN,'1',false) || get_option(self::OPEN)==='1';
    }

    public static function completed(): void {
        delete_option(self::OPEN);
    }

    private static function provider_configured(array $provider): bool {
        return ($provider['connections']['openai-default']['status']??null)==='verified'
            && ManagedProviderAdmin::setup_model_ready($provider);
    }

    private static function spending_configured(?array $spending): bool {
        $funding=$spending['funding']??[];
        return array_key_exists('daily_query_limit',$spending['policy']??[])
            && ($funding['openai_project']??null)===ManagedProviderAdmin::project()
            && in_array('openai-default',$funding['connections']??[],true);
    }

    public static function configured(?array $provider=null): bool {
        return BackendSetup::config()!==null
            && self::provider_configured($provider ?? ManagedProviderAdmin::setup_status())
            && self::spending_configured(LiveAdmin::state());
    }

    public static function render(): void {
        if (!manage()) wp_die('Access denied.','',['response'=>403]);
        $hosting=BackendSetup::config()!==null;
        $provider=$hosting ? ManagedProviderAdmin::setup_status() : [];
        $openai=self::provider_configured($provider);
        $spending=$openai ? LiveAdmin::state() : null;
        $limits=self::spending_configured($spending);
        $furthest=!$hosting ? 1 : (!$openai ? 2 : (!$limits ? 3 : 5));
        $steps=array_keys(self::STEPS);
        $asked=isset($_GET['tab']) ? wp_unslash($_GET['setup_step']??null) : 'welcome';
        $number=is_string($asked) ? array_search($asked,$steps,true) : false;
        if ($number===false) {
            $number=$furthest===5 && (DocumentIntakeAdmin::embedding_status()['state']??null)!=='ready' ? 4 : $furthest;
        }
        $number=min($number,$furthest);
        self::$stage=$steps[$number];
        $index=$number===5 ? DocumentIntakeAdmin::embedding_status() : [];

        ?>
        <div class="wrap aurora-setup-wrap">
        <article class="aurora-setup" aria-labelledby="aurora-setup-title">
            <header class="aurora-setup-header">
                <div class="aurora-setup-brand"><span class="dashicons dashicons-book-alt" aria-hidden="true"></span>
                <div><h1 id="aurora-setup-title">Aurora Reference</h1><p>First-time setup</p></div></div>
                <p>Step <?php echo esc_html((string) ($number + 1)); ?> of <?php echo esc_html((string) count($steps)); ?></p>
            </header>
            <nav aria-label="Setup progress"><ol class="aurora-setup-steps">
                <?php foreach (self::STEPS as $step=>$label):
                    $i=array_search($step,$steps,true); ?>
                    <li <?php if ($i===$number) echo 'aria-current="step"'; ?> class="<?php echo $i<=$number?'aurora-step-visited':''; ?>">
                    <?php if ($i<=$furthest && $i!==$number): ?><a href="<?php echo esc_url(self::url($step)); ?>"><?php echo esc_html($label); ?></a>
                    <?php else: ?><span><?php echo esc_html($label); ?></span><?php endif; ?>
                    </li>
                <?php endforeach; ?>
            </ol></nav>
            <div class="aurora-setup-body">
            <?php switch (self::$stage) {
                case 'welcome':
                    echo '<h2>Research the documents you trust</h2><p>Aurora Reference gives WordPress administrators a private document library. You can search the library or choose a document and follow citations back to the source.</p>';
                    echo '<p>You’ll connect your own OpenAI project and set a spending ceiling. You can add documents now or come back to them later.</p>';
                    break;
                case 'hosting':
                    echo '<h2>Check your hosting environment</h2><p>Aurora finds a supported Python interpreter and installs its bundled dependencies in private storage.</p>';
                    BackendSetup::render_hosting_setup();
                    break;
                case 'openai':
                    echo '<h2>Connect your OpenAI account</h2><ol><li>Create or choose a project in the OpenAI API platform and copy its project ID. <a href="https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform" target="_blank" rel="noopener noreferrer">OpenAI project setup guide (opens in a new tab)</a></li>'.
                        '<li>Select that project and create a secret key. Copy it when shown, then paste it below and verify the connection. <a href="https://platform.openai.com/api-keys" target="_blank" rel="noopener noreferrer">OpenAI API keys (opens in a new tab)</a></li></ol>'.
                        '<p>OpenAI bills your project directly. Indexing sends published excerpts. Research sends your question and selected excerpts. Connection verification checks access to the model list.</p>';
                    ManagedProviderAdmin::render_connection_setup($provider);
                    break;
                case 'spending':
                    echo '<h2>Control your spending</h2><p>Set a monthly dollar ceiling and, if you want, a token ceiling and daily question limit. A zero dollar ceiling blocks paid work.</p>';
                    if ($limits) {
                        $l=$spending['limits'];$daily=$spending['policy']['daily_query_limit'];
                        echo '<dl class="aurora-hosting-checks"><div><dt>Monthly spending ceiling (USD)</dt><dd>'.esc_html(UsageAdmin::format_money($l['dollars_micro'])).'</dd></div>'.
                            '<div><dt>Monthly token ceiling</dt><dd>'.esc_html($l['tokens']===null?'No separate limit':number_format_i18n($l['tokens'])).'</dd></div>'.
                            '<div><dt>Daily question limit</dt><dd>'.esc_html($daily===null?'Unlimited':number_format_i18n($daily)).'</dd></div></dl>'.
                            '<p><a href="'.esc_url(dashboard_url('limits')).'">Manage spending in Usage</a></p>';
                    } else render_spending_setup($spending);
                    break;
                case 'documents':
                    DocumentIntakeAdmin::render(true);
                    break;
                case 'ready':
                    self::render_ready($index);
                    break;
            } ?>
            </div>
            <footer class="aurora-setup-actions">
                <div><?php if ($number>0): ?><a class="button" href="<?php echo esc_url(self::url($steps[$number-1])); ?>">Back</a><?php endif; ?>
                <?php if ($number!==5): ?><a href="<?php echo esc_url(dashboard_url('ask')); ?>">Leave setup</a><?php endif; ?></div>
                <?php if ($number===5): $indexed=($index['state']??null)==='ready'; ?>
                    <a class="button button-primary" href="<?php echo esc_url($indexed ? dashboard_url('ask') : self::url('documents')); ?>"><?php
                        echo $indexed ? 'Open Research' : 'Open Documents'; ?></a>
                <?php elseif ($number<$furthest): ?><a class="<?php echo $number===4 ? 'button' : 'button button-primary'; ?>" href="<?php echo esc_url(self::url($steps[$number+1])); ?>"><?php
                    echo $number===4 ? 'Finish configuration' : 'Continue'; ?></a>
                <?php endif; ?>
            </footer>
        </article>
        </div>
        <?php
    }

    private static function render_ready(array $index): void {
        $status=ManagedProviderAdmin::setup_status(true);
        echo '<h2>Your workspace is configured</h2>';
        echo '<p>To add Aurora to your website, <a href="'.esc_url(dashboard_url('website')).'">choose website placement and access</a>.</p>';
        WebsiteSettings::guidance();
        if (($index['state']??null)==='ready') {
            echo '<p class="aurora-setup-verified">Your published documents are indexed.</p>';
        } elseif (in_array($index['state']??null,['queued','building'],true)) {
            echo '<p>Indexing is in progress. Research needs a current index.</p>';
        } else {
            $has_publication=!empty($index['passages']);
            echo '<p>'.($has_publication ? 'Your documents are published. Review and build the required index in Documents.' :
                'To start researching, upload a document, review and publish it, then build its index in Documents.').'</p>';
        }
        if (!empty($status['enabled'])) {
            echo '<p class="aurora-setup-verified">Research is enabled.</p>';
            return;
        }
        if (($status['paused']??null)===true) echo '<p>Research is paused. You can enable it once the library and account are ready.</p>';
        render_initial_answer_policy();
        if (!empty($status['ready']) && isset($status['reservation']['cost'],$status['reservation']['tokens'])) {
            echo '<p>Review the maximum Aurora can set aside for a Fast question before enabling research. Other modes have their own reservations.</p><p><strong>Fast reservation</strong> · '.esc_html(
                UsageAdmin::format_money($status['reservation']['cost']).' USD · '.
                number_format_i18n($status['reservation']['tokens']).' tokens').'</p>';
            ManagedProviderAdmin::render_enable($status);
        } else {
            $problem=$status['configuration_problem']??$status['execution_problem']??null;
            if (is_string($problem)) echo '<p role="status">'.esc_html(ManagedProviderAdmin::message($problem)).'</p>';
            echo '<p><a href="'.esc_url(self::url('documents')).'">Review documents and indexing</a> or '.
                '<a href="'.esc_url(self::url('openai')).'">review the OpenAI connection</a>.</p>';
        }
    }
}
