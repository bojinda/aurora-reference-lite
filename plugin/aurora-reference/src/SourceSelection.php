<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** A source-selection intent is not a grant or a resolved document list. */
final class SourceSelection {
    public static function valid(array $p): bool {
        $explicit = array_key_exists('agreement', $p);
        $automatic = array_key_exists('source_scope', $p);
        if ($explicit === $automatic) return false;
        if ($automatic) return $p['source_scope'] === 'relevant' || self::document($p)!==null;
        return is_string($p['agreement']) && preg_match('/^[a-z0-9][a-z0-9_-]{0,63}$/D', $p['agreement']) === 1;
    }
    public static function document(array $p): ?string {
        return is_string($p['source_scope']??null) && preg_match('/^document:(D-[a-f0-9]{32})$/D',$p['source_scope'],$match)
            ? $match[1] : null;
    }
    public static function permits(array $p, array $available): bool {
        if (!self::valid($p) || !$available) return false;
        // Relevant is an intent only, never a wildcard grant. Future retrieval must
        // resolve an approved, applicable scope before reading any evidence.
        return isset($p['source_scope']) || in_array($p['agreement'], array_column($available, 'id'), true);
    }
}
