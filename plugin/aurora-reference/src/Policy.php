<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

final class Policy {
    public const ADMIN = 'administrator';
    public const MANAGE = 'tcrc_ca_manage';

    public static function administrator(\WP_User $user): bool {
        return $user->exists() && in_array(self::ADMIN, $user->roles, true) &&
            user_can($user, 'manage_options') && user_can($user, self::MANAGE);
    }

    public static function permits(array $facts, string $mode): bool {
        return $mode === 'standard' && (($facts['administrator'] ?? false) || ($facts['registered'] ?? false) || ($facts['guest'] ?? false)) &&
            ($facts['managed_site'] ?? false);
    }

    public static function edits_allowed(): bool {
        if (!manage()) return false;
        if (!BackendSetup::site()) return false;
        if (get_option(BackendSetup::OPTION, null) === null) return true;
        $summary = BackendSetup::provider_control(['action'=>'state','actor'=>get_current_user_id()])['summary'] ?? [];
        return ($summary['paused'] ?? false) === true && ($summary['active_requests'] ?? null) === 0;
    }
}
