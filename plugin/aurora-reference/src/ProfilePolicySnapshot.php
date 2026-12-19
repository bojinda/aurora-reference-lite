<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

/**
 * M3G.2B: internal-only saved policy read. Not a REST handler or permission grant.
 * All caller authorization and spending fences remain separate. No option writes.
 */
function profile_policy_snapshot(): array {
    global $wpdb;
    try {
        // Read the actual single option row, not get_option's cached/default/
        // filtered value. The editor's insert/CAS changes the row atomically.
        // Missing, oversized, corrupt, or ambiguous results fail closed.
        $prior = $wpdb->suppress_errors(true);
        try {
            $rows = $wpdb->get_col($wpdb->prepare(
                "SELECT option_value FROM %i WHERE option_name = %s LIMIT 2",
                $wpdb->options, AnswerPolicy::OPTION
            ));
            if ($wpdb->last_error !== '') throw new \RuntimeException();
        } finally { $wpdb->suppress_errors($prior); }
        if (!is_array($rows) || count($rows) !== 1 || !is_string($rows[0]) || strlen($rows[0]) > 100000) throw new \RuntimeException();
        // No serialized object construction from a corrupt option.
        $saved = @unserialize($rows[0], ['allowed_classes'=>false, 'max_depth'=>16]);
        if (!AnswerPolicy::valid_store($saved) || serialize($saved) !== $rows[0]) throw new \RuntimeException();
        return ['schema'=>1, 'saved_policy'=>$saved,
            'php_core_digest'=>AnswerPolicy::core_digest(),
            'php_policy_digest'=>AnswerPolicy::digest($saved['policy']),
            'php_instructions_digest'=>hash('sha256', AnswerPolicy::compose($saved['policy']))];
    } catch (\Throwable $e) {
        throw new \RuntimeException('Saved research instructions unavailable.');
    }
}
