<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;
require_once __DIR__.'/SettingsHelp.php';

/** Administrator controls for the managed accounting ledger. */
final class LiveAdmin {
    public const ACTION='tcrc_ca_live_prepare';
    public const INDEXED_MAX_TOKENS=1000000000000;
    public const INDEXED_MAX_DOLLARS=1000000000000; // existing ledger validation bound
    public static function allowed():bool {return BackendSetup::site() && manage();}
    public static function exchange(array $wire):array {
        if(!self::allowed()||array_key_exists('actor',$wire)||!in_array($wire['action']??null,
            ['state','configure','query-policy'],true))
            return ['kind'=>'unknown'];
        $result = BackendSetup::provider_control($wire + ['actor'=>get_current_user_id()]);
        return isset($result['error'])
            ? ['kind'=>'refused','reason'=>$result['error']==='accounting_busy'?'live_busy':$result['error']]
            : ['kind'=>'ok','data'=>$result];
    }
    public static function call(array $wire):?array {$r=self::exchange($wire);return $r['kind']==='ok'?$r['data']:null;}
    public static function number($v,int $max):bool {return is_int($v)&&$v>=0&&$v<=$max;}
    public static function valid_allowance($a):bool {return is_array($a)&&count($a)===2&&array_key_exists('daily',$a)&&($a['daily']===null||self::number($a['daily'],1000000))&&self::number($a['monthly']??null,1000000);}
    public static function valid_policy($p):bool {
        if (is_array($p) && array_key_exists('daily_query_limit',$p))
            return count($p)===1 && ($p['daily_query_limit']===null ||
                (self::number($p['daily_query_limit'],1000000) && $p['daily_query_limit']>0));
        if(!is_array($p)||count($p)!==3||!is_array($p['roles']??null)||!is_array($p['overrides']??null)||
            count($p['roles'])>128||count($p['overrides'])>10000)return false;
        if(array_key_exists('standard_default',$p)){
            if(!self::valid_allowance($p['standard_default']))return false;
        }else{
            $c=$p['ceilings']??null;
            if(!is_array($c)||count($c)!==2||!self::valid_allowance($c['standard']??null)||
                ($c['advanced']??null)!==UsageAdmin::zero())return false;
        }
        foreach($p['roles'] as $id=>$m){if(!is_string($id)||!preg_match('/^[A-Za-z0-9_-]{1,128}$/D',$id)||!is_array($m)||count($m)!==2||($m['advanced']??null)!==UsageAdmin::zero()||!self::valid_allowance($m['standard']??null))return false;}
        foreach($p['overrides'] as $id=>$m){if(!preg_match('/^[1-9][0-9]{0,18}$/D',(string)$id)||!is_array($m)||count($m)!==1||!self::valid_allowance($m['standard']??null))return false;}
        return true;
    }
    public static function state():?array {
        $s=self::call(['action'=>'state']);return self::validate_state($s);
    }
    public static function validate_state($s):?array {
        if(!is_array($s)||($s['service']??null)!=='managed-backend'||($s['transport']??null)!=='controls-only')return null;
        if(!in_array($s['credential']??null,['not_configured','staged_not_verified','unavailable'],true)||!self::number($s['configuration_revision']??null,PHP_INT_MAX)||$s['configuration_revision']===0||!self::number($s['policy_revision']??null,PHP_INT_MAX)||$s['policy_revision']===0||!self::valid_policy($s['policy']??null))return null;
        $l=$s['limits']??null;$b=$s['summary']??null;$p=$s['profile']??null;
        if(!is_array($l)||!self::number($l['dollars_micro']??null,self::INDEXED_MAX_DOLLARS)||!array_key_exists('tokens',$l)||($l['tokens']!==null&&!self::number($l['tokens'],self::INDEXED_MAX_TOKENS))||!is_bool($l['standard_staged']??null)||!is_array($b)||!is_bool($b['paused']??null)||!is_bool($b['fault']??null)||!is_array($p)||!array_key_exists('standard',$p)||!array_key_exists('advanced',$p)||count($p)!==2)return null;
        if($p['advanced']!==null||($p['standard']!==null&&!ModelAdmin::model_id($p['standard'])))return null;
        foreach(['settled_cost','reserved_cost','uncertain_cost','used_cost','available_cost','settled_tokens','reserved_tokens','uncertain_tokens','used_tokens','active_requests'] as $key)if(!self::number($b[$key]??null,1000000000000000))return null;
        if($b['used_cost']!==$b['settled_cost']+$b['reserved_cost']+$b['uncertain_cost']||$b['used_tokens']!==$b['settled_tokens']+$b['reserved_tokens']+$b['uncertain_tokens']||$b['available_cost']!==max(0,$l['dollars_micro']-$b['used_cost'])||!array_key_exists('available_tokens',$b)||$b['available_tokens']!==($l['tokens']===null?null:max(0,$l['tokens']-$b['used_tokens'])))return null;
        return $s;
    }
    public static function nonce(string $kind,string $op):string {return self::ACTION.'_'.$kind.'_'.$op;}
    public static function message(string $reason):string {
        return ['saved'=>'Live settings saved. Profile activation is managed separately.',
            'pause_required'=>'Pause research before changing these settings.',
            'migration_accounting_reconciliation'=>'Reconcile the restored spending allocation before making further policy changes.',
            'query_policy_review_required'=>'Review the previous query restrictions and confirm the new site-wide policy.',
            'invalid_daily_limit'=>'Enter a positive daily limit or leave it blank for no daily limit.',
            'invalid_dollar_limit'=>'Enter a dollar amount within the displayed limit.',
            'invalid_token_limit'=>'Enter a supported token ceiling, or leave it blank to use only the dollar ceiling.',
            'advanced_not_configured'=>'Advanced research is unavailable for this configuration.',
            'migration_allocation_expired'=>'Authorize a recurring monthly allocation before starting new paid work.',
            'migration_recurring_period'=>'The recurring allocation can start after the reviewed migration period ends.',
            'migration_allocation_exceeded'=>'Enter ceilings within the approved allocation, including any applicable token ceiling.',
            'live_busy'=>'The private provider is busy. Refresh and review before submitting again.'][ $reason ]??UsageAdmin::message($reason);
    }
    public static function outcome(string $reason):string {return in_array($reason,['invalid_dollar_limit','invalid_token_limit','invalid_daily_limit','query_policy_review_required'],true)?'rejected':UsageAdmin::outcome($reason);}
    public static function wire(array $p,array $s,array $profile):array {
        if (($p['profile_revision']??null)!==UsageAdmin::profile_revision($profile))
            throw new \InvalidArgumentException('profile');
        if (!$s['summary']['paused']) throw new \InvalidArgumentException('pause_required');
        if ($p['kind']==='daily-limit') {
            $revision=UsageAdmin::bounded($p['policy_revision']??null,PHP_INT_MAX);
            if (!$revision) throw new \InvalidArgumentException('revision');
            $reviewed=($p['reviewed']??null)==='1';
            if (!array_key_exists('daily_query_limit',$s['policy']) && !$reviewed)
                throw new \InvalidArgumentException('query_policy_review_required');
            $limit=UsageAdmin::bounded($p['daily_limit']??null,1000000,true);
            if ($limit===0) throw new \InvalidArgumentException('invalid_daily_limit');
            return ['action'=>'query-policy','operation'=>$p['operation'],'revision'=>$revision,
                'limit'=>$limit,'reviewed'=>$reviewed];
        }
        $revision=UsageAdmin::bounded($p['revision']??null,PHP_INT_MAX);
        if ($s['configuration_revision']!==$revision) throw new \InvalidArgumentException('stale_control');
        if (!in_array($p['standard_staged']??null,['0','1'],true)) throw new \InvalidArgumentException('mode');
        if (($p['confirm']??null)!=='1') throw new \InvalidArgumentException('confirm');
        $d=UsageAdmin::money($p['dollars']??null);
        $limits=['dollars_micro'=>$d,'tokens'=>UsageAdmin::bounded($p['tokens']??null,self::INDEXED_MAX_TOKENS,true),
            'standard_staged'=>$p['standard_staged']==='1'];
        if (($p['recurring']??null)==='1') $limits['recurring']=true;
        return ['action'=>'configure','revision'=>$revision,'limits'=>$limits];
    }
}
function live_prepare_reply(string $reason):void {
    $outcome=LiveAdmin::outcome($reason);
    if (wp_unslash($_SERVER['HTTP_ACCEPT']??'')==='application/json') {
        nocache_headers();
        wp_send_json(['outcome'=>$outcome,'message'=>LiveAdmin::message($reason)],$outcome==='accepted'?200:($outcome==='rejected'?422:409));
    }
    wp_safe_redirect(add_query_arg('usage_notice',$reason,SetupWizard::return_to('spending',dashboard_url('limits'))));
    exit;
}
function live_prepare_save():void {
    if (!LiveAdmin::allowed()) wp_die('Access denied.','',['response'=>403]);
    if (wp_unslash($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('POST required.','',['response'=>405]);
    $p=wp_unslash($_POST);
    $kind=$p['kind']??null;$op=$p['operation']??null;
    if (!in_array($kind,['configure','daily-limit'],true) || !is_string($op) || !preg_match('/^[a-f0-9]{32}$/D',$op))
        wp_die('Invalid action.','',['response'=>400]);
    if (!is_string($p['tcrc_live_nonce']??null) || !wp_verify_nonce($p['tcrc_live_nonce'],LiveAdmin::nonce($kind,$op)))
        wp_die('Invalid request.','',['response'=>403]);
    $s=LiveAdmin::state();$profile=organization();
    if ($s===null || $profile===null) { live_prepare_reply('not_accepted'); return; }
    $restored_policy = $kind === 'daily-limit' && ($s['migration_query_pending']??false);
    if (($s['summary']['fault'] && !$restored_policy) || $s['summary']['active_requests']) {
        live_prepare_reply('accounting_fault'); return;
    }
    try { $wire=LiveAdmin::wire($p,$s,$profile); }
    catch (\InvalidArgumentException $e) { live_prepare_reply($e->getMessage()); return; }
    $r=LiveAdmin::exchange($wire);
    $v=$r['data']??[];$rev=$wire['revision'];
    $accepted=in_array($v['status']??null,['saved','already_saved'],true) && in_array($v['revision']??null,[$rev,$rev+1],true);
    live_prepare_reply($accepted ? 'saved' : ($r['reason']??'not_accepted'));
}
add_action('admin_post_'.LiveAdmin::ACTION,__NAMESPACE__.'\\live_prepare_save');
function live_form_start(string $kind,array $s,array $profile):void {
    $op=bin2hex(random_bytes(16)); ?>
    <form action="<?php echo esc_url(SetupWizard::post_url('spending')); ?>" method="post" data-tcrc-usage-form>
    <p class="tcrc-usage-feedback" role="alert" tabindex="-1" hidden></p>
    <?php foreach(['action'=>LiveAdmin::ACTION,'kind'=>$kind,'operation'=>$op,'revision'=>(string)$s['configuration_revision'],
        'policy_revision'=>(string)$s['policy_revision'],'profile_revision'=>UsageAdmin::profile_revision($profile),
        'tcrc_live_nonce'=>wp_create_nonce(LiveAdmin::nonce($kind,$op))] as $key=>$v): ?>
        <input type="hidden" name="<?php echo esc_attr($key); ?>" value="<?php echo esc_attr($v); ?>">
    <?php endforeach;
}
function render_live_usage():void {
    if(!LiveAdmin::allowed())return;
    $s=LiveAdmin::state();
    $history=isset($s['lifetime'])?ManagedProviderAdmin::recorded_history():null;
    ?>
    <section class="tcrc-dash-panel"><div class="tcrc-dash-heading"><div><h2>Recorded live usage <?php settings_help('recorded-live-usage', 'Recorded live usage'); ?></h2>
    <p>Lifetime settlements and outstanding obligations for this assistant.</p>
    </div><span class="tcrc-dash-chip">USD</span></div>
    <?php if($s===null||$history===null): ?><p>Recorded accounting is unavailable.</p><?php else:$b=$s['summary'];
        foreach(['settled_cost','settled_tokens'] as $key)$b[$key]=$s['lifetime'][$key]+($history[$key]??0);
        foreach(['reserved_cost','uncertain_cost','active_requests'] as $key)$b[$key]+=$history[$key]??0;
    ?>
    <div class="tcrc-dash-grid four"><?php dash_metric('Settled API spending',UsageAdmin::format_money($b['settled_cost']));dash_metric('Settled tokens',number_format_i18n($b['settled_tokens']), '', 'research-usage-stages');dash_metric('Reserved cost',UsageAdmin::format_money($b['reserved_cost']));dash_metric('Unresolved cost',UsageAdmin::format_money($b['uncertain_cost'])); ?></div>
    <p>Outstanding requests: <?php echo esc_html((string)$b['active_requests']); ?>. Accounting: <?php echo $b['fault']?'Stopped; reconciliation required':($b['paused']?'Paused':'Research enabled'); ?>. Costs are application records, not an independently verified provider invoice.</p><?php endif; ?></section>
    <?php
}
function render_live_controls():void {
    if(!LiveAdmin::allowed())return;
    $s=LiveAdmin::state();$profile=organization();
    if($s===null||$profile===null){echo '<section class="tcrc-dash-panel"><h2>Global spending protection</h2><p>Private provider management is unavailable. Do not assume research is paused.</p></section>';return;}
    $l=$s['limits'];$b=$s['summary'];$p=$s['policy'];$notice=wp_unslash($_GET['usage_notice']??'');
    if(is_string($notice)&&($notice==='saved'||isset(UsageAdmin::MESSAGES[$notice])||in_array($notice,['invalid_daily_limit','query_policy_review_required','migration_accounting_reconciliation','invalid_dollar_limit','invalid_token_limit','advanced_not_configured','live_busy','pause_required','migration_allocation_expired',
        'migration_recurring_period','migration_allocation_exceeded'],true)))echo '<div class="notice notice-'.($notice==='saved'?'success':'error').'"><p>'.esc_html(LiveAdmin::message($notice)).'</p></div>';
    ?>
    <section class="tcrc-dash-panel"><div class="tcrc-dash-heading"><div><h2>Global spending protection <?php settings_help('spending-allowances', 'Spending and query allowances'); ?></h2><p>Monthly spending and token limits for Standard research.</p></div><span class="tcrc-dash-chip"><?php echo 'Administrator research'; ?></span></div>
    <p class="tcrc-dash-info">Saving allowances does not activate a profile. The current accounting ceiling is <?php echo esc_html(UsageAdmin::money_input($l['dollars_micro'])); ?> USD. Requests use this ledger; unresolved obligations are never refunded automatically.</p>
    <div class="tcrc-dash-grid four"><?php dash_metric('Available allocation',UsageAdmin::format_money($b['available_cost']), '', 'spending-balances');dash_metric('Available tokens',$b['available_tokens']===null?'No independent cap':number_format_i18n($b['available_tokens']));dash_metric('Active or uncertain',number_format_i18n($b['active_requests']));dash_metric('Accounting fault',$b['fault']?'Stopped':'None'); ?></div>
    <?php if(($s['spending_problem']??null)==='migration_allocation_expired'): ?>
        <p>The reviewed migration allocation has expired. Authorize a recurring monthly limit to fund new paid work.</p>
    <?php endif; ?>
    <?php if($b['fault']||$b['active_requests']): ?><p><strong>Accounting is stopped.</strong> Review the live usage and reconcile the outstanding obligation before changing spending limits.</p></section><?php ManagedProviderAdmin::render_funding($s);
        if (($s['migration_query_pending']??false) && !array_key_exists('daily_query_limit',$p)
            && $b['paused'] && !$b['active_requests']) render_daily_limit_controls($s,$profile);
        return; endif; ?>
    <?php if(!$b['paused']): ?><p>Pause research on the Providers page before editing settings.</p></section><?php ManagedProviderAdmin::render_funding($s); return; endif; ?>
    <?php render_monthly_limit_fields($s,$profile); ?></section>
    <?php ManagedProviderAdmin::render_funding($s); ?>
    <?php render_daily_limit_controls($s,$profile);
}

function render_monthly_limit_fields(array $s,array $profile): void {
    $l=$s['limits'];
?>
    <?php live_form_start('configure',$s,$profile); ?>
      <div class="tcrc-dash-grid two"><div class="tcrc-dash-field"><?php setting_label('global-dollar-ceiling','Monthly dollar ceiling (USD)','tcrc-global-dollars'); ?><input id="tcrc-global-dollars" required type="number" name="dollars" min="0" max="<?php echo esc_attr((string)(LiveAdmin::INDEXED_MAX_DOLLARS/1000000)); ?>" step="0.000001" value="<?php echo esc_attr(UsageAdmin::money_input($l['dollars_micro'])); ?>"></div><div class="tcrc-dash-field"><?php setting_label('monthly-token-ceiling','Token ceiling (blank = no independent cap)','tcrc-global-tokens'); ?><input id="tcrc-global-tokens" type="number" name="tokens" min="0" max="<?php echo esc_attr((string)LiveAdmin::INDEXED_MAX_TOKENS); ?>" step="1" value="<?php echo esc_attr((string)($l['tokens']??'')); ?>"></div></div>
      <input type="hidden" name="standard_staged" value="<?php echo $l['standard_staged']?'1':'0'; ?>">
      <?php if(($s['spending_problem']??null)==='migration_allocation_expired'): ?>
          <p><label><input type="checkbox" name="recurring" value="1"> Authorize these ceilings for this and subsequent accounting months.</label> <?php settings_help('recurring-spending-limits', 'Recurring spending limits'); ?></p>
      <?php endif; ?>
      <p><label><input type="checkbox" name="confirm" value="1" required> Confirm spending limits.</label></p>
      <p class="submit"><?php submit_button('Save spending limits', 'primary', 'submit', false); ?> <?php settings_help('save-spending-limits', 'Save spending limits'); ?></p></form>
        <?php
}

function render_daily_limit_controls(array $s,array $profile): void {
    $p=$s['policy'];$b=$s['summary'];
?>
    <section class="tcrc-dash-panel"><h2>Daily query limit</h2>
    <p><?php echo esc_html(number_format_i18n($s['daily_queries']??0).' counted today · '.$b['timezone']); ?></p>
    <?php $needs_confirmation=!array_key_exists('daily_query_limit',$p);
          $initial=($s['initial_query_policy']??false)===true; ?>
    <?php if ($needs_confirmation && !$initial): ?>
        <p>Review the recorded limits before replacing them with one shared daily limit. The previous policy will be kept in the accounting audit.</p>
        <?php if (isset($s['archived_query_policy'])) render_previous_query_policy($s['archived_query_policy'],'Policy from restored backup'); ?>
        <?php render_previous_query_policy($p,'Previous local policy'); ?>
    <?php endif; ?>
    <?php live_form_start('daily-limit',$s,$profile); ?>
    <p><label>Queries per day <input type="number" min="1" max="1000000" name="daily_limit"
        value="<?php echo esc_attr((string)($p['daily_query_limit']??'')); ?>" placeholder="No daily limit"></label></p>
    <p>Leave blank for no daily limit. Spending and token ceilings still apply.</p>
    <?php if ($needs_confirmation): ?>
        <p><label><input type="checkbox" name="reviewed" value="1" required> <?php echo $initial
            ? 'Confirm the daily question limit for this site.'
            : 'I reviewed the prior restrictions and approve replacing them with this installation-wide policy.'; ?></label></p>
    <?php endif; ?>
    <?php submit_button('Save daily query limit'); ?></form></section>
    <?php
}

function render_spending_setup(?array $s): void {
    $profile=organization();
    if ($s===null || $profile===null) {
        echo '<p>The private workspace could not confirm your spending settings.</p>';
        return;
    }
    $notice=wp_unslash($_GET['usage_notice']??null);
    if (is_string($notice)) echo '<p role="status">'.esc_html(LiveAdmin::message(sanitize_key($notice))).'</p>';
    if (!$s['summary']['paused'] || $s['summary']['fault'] || $s['summary']['active_requests']) {
        echo '<p>Review Usage before making changes. Your existing spending and query limits remain in effect.</p>';
        return;
    }
    render_monthly_limit_fields($s,$profile);
    render_daily_limit_controls($s,$profile);
    $project=ManagedProviderAdmin::project();
    $funding=$s['funding']??[];
    if (($funding['openai_project']??null)===$project && in_array('openai-default',$funding['connections']??[],true)) {
        echo '<p class="aurora-setup-verified">Aurora can use the saved budget for this OpenAI project.</p>';
    } else ManagedProviderAdmin::render_funding($s,true);
}

function render_previous_query_policy(array $policy,string $heading):void {
    echo '<details><summary>'.esc_html($heading).'</summary>';
    if (array_key_exists('daily_query_limit',$policy)) {
        echo '<p>'.esc_html('Daily limit: '.($policy['daily_query_limit']??'unlimited')).'</p>';
    } else {
        $display=static function (string $label,array $row):void {
            echo '<li>'.esc_html($label.' — daily '.($row['daily']??'unlimited').', monthly '.$row['monthly']).'</li>';
        };
        echo '<ul>';
        $base=$policy['standard_default']??$policy['ceilings']['standard']??null;
        if ($base!==null) $display(isset($policy['standard_default'])?'Default':'Ceiling',$base);
        foreach ($policy['roles'] as $role=>$modes) $display('Role '.$role,$modes['standard']);
        foreach ($policy['overrides'] as $account=>$modes) $display('Administrator #'.$account,$modes['standard']);
        echo '</ul>';
    }
    echo '</details>';
}
