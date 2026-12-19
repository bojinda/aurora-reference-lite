<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;
require_once __DIR__.'/SettingsHelp.php';

const ANSWER_ACTION = 'tcrc_ca_save_answer_policy';

function answer_policy_allowed(): bool { return BackendSetup::site() && manage(); }

function clear_draft_option_cache(string $option): void {
    wp_cache_delete($option, 'options');
    wp_cache_delete('alloptions', 'options');
    wp_cache_delete('notoptions', 'options');
}

/** Atomic option comparison: a stale admin form cannot overwrite a newer draft. */
function persist_answer_policy($old, array $next): string {
    return persist_draft_option(AnswerPolicy::OPTION, $old, $next);
}

function persist_draft_option(string $option, $old, array|string $next): string {
    global $wpdb;
    if ($old === null) {
        // WordPress add_option() uses an upsert after its absence check. Two
        // first saves can therefore overwrite each other. Use the unique
        // option_name constraint with a true insert; never update a winner.
        $suppressed = $wpdb->suppress_errors(true);
        try {
            $inserted = $wpdb->query($wpdb->prepare(
                "INSERT INTO %i (option_name, option_value, autoload) VALUES (%s, %s, %s)",
                $wpdb->options, $option, maybe_serialize($next), 'no'
            ));
        } finally {
            $wpdb->suppress_errors($suppressed);
            clear_draft_option_cache($option);
        }
        if ($inserted !== 1) {
            // A duplicate is a stale initial form. Other SQL failures are
            // unconfirmed saves. Neither case may report success or retry.
            return get_option($option, null) !== null ? 'changed' : 'failed';
        }
    } elseif ($next !== $old) {
        try {
            $changed = $wpdb->query($wpdb->prepare(
                "UPDATE %i SET option_value = %s WHERE option_name = %s AND BINARY option_value = BINARY %s",
                $wpdb->options, maybe_serialize($next), $option, maybe_serialize($old)
            ));
        } finally { clear_draft_option_cache($option); }
        if ($changed === false) return 'failed';
        if ($changed !== 1) return 'changed';
    }
    // Also recheck a no-op: another writer could have changed it after our read.
    clear_draft_option_cache($option);
    return get_option($option, null) === $next ? 'saved' : 'changed';
}

function save_answer_policy(): void {
    if (!answer_policy_allowed()) wp_die('Access denied.', '', ['response'=>403]);
    if (wp_unslash($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') wp_die('POST required.', '', ['response'=>405]);
    $p = wp_unslash($_POST);
    if (!is_array($p) || array_diff(array_keys($p), ['action','expected_revision','core_version','core_digest','answer_nonce','policy','_wp_http_referer']) ||
        ($p['action'] ?? null) !== ANSWER_ACTION || !is_string($p['expected_revision'] ?? null) ||
        preg_match('/^(0|[1-9][0-9]{0,15})$/D', $p['expected_revision']) !== 1 ||
        (int)$p['expected_revision'] > AnswerPolicy::MAX_REVISION ||
        !is_string($p['core_version'] ?? null) || !is_string($p['core_digest'] ?? null) || preg_match('/^[a-f0-9]{64}$/D', $p['core_digest']) !== 1 || !is_string($p['answer_nonce'] ?? null) ||
        !wp_verify_nonce($p['answer_nonce'], ANSWER_ACTION.'_'.$p['expected_revision'].'_'.$p['core_digest'])) wp_die('Invalid request.', '', ['response'=>403]);
    $current = get_option(AnswerPolicy::OPTION, null);
    $policy = $p['policy'] ?? null;
    if (SetupWizard::posted('ready')) {
        $defaults=AnswerPolicy::defaults('Aurora Reference');
        unset($defaults['schema']);
        if ($p['expected_revision']!=='0' || $policy!==$defaults)
            wp_die('Invalid initial instruction draft.', '', ['response'=>400]);
    }
    $reason = 'invalid';
    if (!Policy::edits_allowed()) $reason = 'active';
    elseif ($p['core_version'] !== AnswerPolicy::CORE_VERSION) $reason = 'changed';
    elseif ($current !== null && !AnswerPolicy::valid_store($current)) $reason = 'failed';
    elseif ((int)$p['expected_revision'] !== ($current['revision'] ?? 0)) $reason = 'changed';
    elseif (is_array($policy) && count($policy) === 2 && isset($policy['organization_name'], $policy['additional_instructions'])) {
        $policy = ['schema'=>1] + $policy;
        if (AnswerPolicy::valid($policy)) {
            try {
                AnswerPolicy::compose($policy); // Validate the installed template before any write.
                if (!hash_equals(AnswerPolicy::core_digest(), $p['core_digest'])) $reason = 'changed';
                else {
                    $next = AnswerPolicy::next($current, (int)$p['expected_revision'], $policy);
                    if ($next !== null) $reason = persist_answer_policy($current, $next);
                }
            } catch (\Throwable $e) { $reason = 'failed'; }
        }
    }
    nocache_headers();
    wp_safe_redirect(add_query_arg('answer_notice', $reason, SetupWizard::return_to('ready',dashboard_url('answers'))), 303);
    exit;
}
add_action('admin_post_'.ANSWER_ACTION, __NAMESPACE__.'\\save_answer_policy');

function answer_policy_form_start(int $revision): void { ?>
      <form action="<?php echo esc_url(SetupWizard::post_url('ready')); ?>" method="post">
        <input type="hidden" name="action" value="<?php echo esc_attr(ANSWER_ACTION); ?>">
        <input type="hidden" name="expected_revision" value="<?php echo esc_attr((string)$revision); ?>">
        <input type="hidden" name="core_version" value="<?php echo esc_attr(AnswerPolicy::CORE_VERSION); ?>">
        <input type="hidden" name="core_digest" value="<?php echo esc_attr(AnswerPolicy::core_digest()); ?>">
        <input type="hidden" name="answer_nonce" value="<?php echo esc_attr(wp_create_nonce(ANSWER_ACTION.'_'.$revision.'_'.AnswerPolicy::core_digest())); ?>">
    <?php
}

function render_initial_answer_policy(): void {
    if (!answer_policy_allowed() || get_option(AnswerPolicy::OPTION,null)!==null || !Policy::edits_allowed()) return;
    $policy=AnswerPolicy::defaults('Aurora Reference');
    unset($policy['schema']);
    if (isset($_GET['answer_notice'])) echo '<p role="alert">The instruction draft could not be saved. Try again or review Research instructions in Settings.</p>';
    echo '<p>Use the provisional instructions to answer in plain language and cite the supporting passages. You can review them later in Settings.</p>';
    answer_policy_form_start(0);
    foreach ($policy as $key=>$value)
        echo '<input type="hidden" name="policy['.esc_attr($key).']" value="'.esc_attr($value).'">';
    echo '<p><button type="submit" class="button">Use provisional research instructions</button></p>';
    echo '</form>';
}

function render_answer_policy(): void {
    if (!answer_policy_allowed()) return;
    $saved = get_option(AnswerPolicy::OPTION, null);
    if ($saved !== null && !AnswerPolicy::valid_store($saved)) {
        echo '<section class="tcrc-dash-panel"><h2>Research instructions</h2><p>Saved instructions are unavailable. Preserve the existing configuration for review.</p></section>';
        return;
    }
    $policy = $saved['policy'] ?? AnswerPolicy::defaults(organization()['title'] ?? 'Knowledge Assistant');
    try { $prompt = AnswerPolicy::compose($policy); } catch (\Throwable $e) {
        echo '<section class="tcrc-dash-panel"><h2>Research instructions</h2><p>The instruction template is unavailable. No changes can be saved.</p></section>';
        return;
    }
    $revision = $saved['revision'] ?? 0;
    $ready = Policy::edits_allowed();
    $notice = wp_unslash($_GET['answer_notice'] ?? '');
    $messages = [
        'saved'=>'Research instruction draft saved. Live research has not been activated.',
        'changed'=>'The draft changed while this form was open. Review the saved instructions before editing again.',
        'active'=>'Pause research and wait for active requests before editing research instructions.',
        'invalid'=>'Instructions were not accepted. Use a short organization label and at most 6,000 UTF-8 bytes of additional guidance.',
        'failed'=>'The save could not be confirmed. Review the saved draft before trying again.',
    ];
    if (is_string($notice) && isset($messages[$notice])) echo '<p class="tcrc-dash-info" role="status">'.esc_html($messages[$notice]).'</p>';
    ?>
    <section class="tcrc-dash-panel">
      <div class="tcrc-dash-heading"><div><h2>Research instructions <?php settings_help('research-instructions','Research instructions'); ?></h2><p>Organization guidance and document research behavior</p></div><span class="tcrc-dash-chip"><?php echo $saved === null ? 'Unsaved draft' : 'Saved draft'; ?></span></div>
      <p class="tcrc-dash-info"><strong>Preparation for live research.</strong> This draft will be used when the next live research profile is qualified and activated. Saving it leaves the currently enabled provider profile in place.</p>
      <p>The assistant is instructed to use supporting documents, include relevant conditions and amendments, cite its sources, and say when the evidence is insufficient. Every question remains independent. Model instructions complement the access checks and spending limits enforced by the application.</p>
      <?php answer_policy_form_start($revision); ?>
        <fieldset>
          <?php if (!$ready): ?><p>Pause research and wait for active requests to edit this draft.</p><?php endif; ?>
          <div class="tcrc-dash-field"><?php setting_label('instruction-organization', 'Organization / assistant name', 'answer-organization'); ?><input id="answer-organization" name="policy[organization_name]" type="text" maxlength="120" required <?php disabled(!$ready); ?> value="<?php echo esc_attr($policy['organization_name']); ?>"><p class="description">A label for the answer instructions. It does not select an agreement or grant access.</p></div>
          <div class="tcrc-dash-field"><?php setting_label('instruction-guidance', 'Additional organization instructions', 'answer-guidance'); ?><textarea id="answer-guidance" name="policy[additional_instructions]" rows="7" maxlength="6000" aria-describedby="answer-guidance-help" <?php disabled(!$ready); ?>><?php echo esc_textarea($policy['additional_instructions']); ?></textarea><p class="description" id="answer-guidance-help">Use this for terminology, tone and explanation style. Maximum 6,000 UTF-8 bytes. Text is used literally; variables such as {date}, HTML and shortcodes are not evaluated. Keep credentials and personal case details out of these shared instructions.</p></div>
          <p class="submit"><button type="submit" class="button button-primary" <?php disabled(!$ready); ?>>Save instruction draft</button> <?php settings_help('instruction-save', 'Save instruction draft'); ?></p>
        </fieldset>
      </form>
    </section>
    <section class="tcrc-dash-panel"><h2>Answer behavior <?php settings_help('instruction-answer-behavior', 'Answer behavior'); ?></h2>
      <table class="widefat striped"><tbody>
        <tr><th scope="row">Answer scope</th><td>Supporting documents only; no automatic general-knowledge fallback</td></tr>
        <tr><th scope="row">Conversation memory</th><td>Each question is independent; previous messages are not sent to the model</td></tr>
        <tr><th scope="row">Missing evidence</th><td>A response can show cited findings and explain what is unresolved. When the evidence offers no relevant finding, Ask displays a missing-evidence message.</td></tr>
        <tr><th scope="row">Use of supplied sources</th><td>Instructions require consideration of relevant definitions, eligibility conditions, exceptions, cross-references and amendments present in the supplied evidence</td></tr>
        <tr><th scope="row">Model options</th><td>Configured under Provider settings; only qualified options will be sent</td></tr>
      </tbody></table>
      <p>If a response asks for a missing detail, include it with the full question in your next request.</p>
      <details><summary><?php echo $saved === null ? 'Composed prompt for the unsaved default draft' : 'Composed prompt for the saved draft'; ?> <?php settings_help('instruction-composed', 'Composed prompt'); ?></summary><p>This is the candidate developer instruction text. It is not the currently active provider prompt. Instructions cannot guarantee correct interpretation; evidence and citation checks remain necessary.</p><pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:32rem;overflow:auto"><?php echo esc_html($prompt); ?></pre></details>
      <?php if ($saved !== null && $saved['history']): ?><details><summary>Previous saved drafts (last 10) <?php settings_help('instruction-history', 'Previous saved drafts'); ?></summary><?php foreach (array_reverse($saved['history']) as $record): ?><h3><?php echo esc_html('Draft '.$record['revision'].' · '.$record['policy']['organization_name']); ?></h3><pre style="white-space:pre-wrap;overflow-wrap:anywhere"><?php echo esc_html($record['policy']['additional_instructions']); ?></pre><?php endforeach; ?></details><?php endif; ?>
    </section>
    <?php
}
