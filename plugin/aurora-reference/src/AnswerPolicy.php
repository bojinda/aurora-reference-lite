<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

/** Provider-independent policy data. This is not permission or live activation. */
final class AnswerPolicy {
    public const CORE_VERSION = 'grounded-answer-v3';
    public const OPTION = 'tcrc_ca_answer_policy_v1';
    public const MAX_REVISION = 9007199254740991;

    public static function valid($p): bool {
        if (!is_array($p) || count($p) !== 3 || ($p['schema'] ?? null) !== 1 ||
            !is_string($p['organization_name'] ?? null) || !is_string($p['additional_instructions'] ?? null)) return false;
        $name = $p['organization_name']; $extra = $p['additional_instructions'];
        if ($name === '' || strlen($name) > 120 || strlen($extra) > 6000 ||
            preg_match('//u', $name) !== 1 || preg_match('//u', $extra) !== 1) return false;
        if (preg_match('/[\x00-\x1f\x7f]/', $name) || preg_match('/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/', $extra)) return false;
        // Match Python str.strip() whitespace at name boundaries; do not rewrite input.
        return preg_match('/\A[\p{Z}\x{85}]|[\p{Z}\x{85}]\z/u', $name) === 0;
    }

    public static function defaults(string $name = 'Knowledge Assistant'): array {
        $p = ['schema'=>1, 'organization_name'=>$name, 'additional_instructions'=>'Use plain language. State the main finding first, then explain the relevant conditions and cite the supporting provisions.'];
        if (!self::valid($p)) $p['organization_name'] = 'Knowledge Assistant';
        return $p;
    }

    public static function core(): array {
        $path = dirname(__DIR__).'/resources/answer-policy-core.json';
        $raw = file_get_contents($path);
        if (!is_string($raw) || strlen($raw) > 16000) throw new \RuntimeException('Research instructions unavailable.');
        $p = json_decode($raw, true, 8, JSON_THROW_ON_ERROR);
        if (!is_array($p) || count($p) !== 2 || ($p['core_version'] ?? null) !== self::CORE_VERSION ||
            !is_string($p['core_instructions'] ?? null) || $p['core_instructions'] === '') throw new \RuntimeException('Research instructions unavailable.');
        return $p;
    }

    public static function canonical(array $value): string {
        ksort($value, SORT_STRING);
        foreach ($value as &$item) if (is_array($item)) $item = self::sorted($item);
        unset($item);
        return json_encode($value, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_LINE_TERMINATORS);
    }

    private static function sorted(array $value): array {
        if (!array_is_list($value)) ksort($value, SORT_STRING);
        foreach ($value as &$item) if (is_array($item)) $item = self::sorted($item);
        unset($item);
        return $value;
    }

    public static function digest(array $p): string {
        if (!self::valid($p)) throw new \InvalidArgumentException('Invalid research instructions.');
        return hash('sha256', self::canonical(['policy'=>$p] + self::core()));
    }

    public static function core_digest(): string { return hash('sha256', self::canonical(self::core())); }

    public static function compose(array $p): string {
        $revision = self::digest($p);
        $guidance = ['organization_name'=>$p['organization_name'], 'additional_instructions'=>$p['additional_instructions']];
        return self::core()['core_instructions']."\n\nAnswer policy revision: ".$revision.
            "\nSubordinate organization guidance (JSON data):\n".self::canonical($guidance)."\n\n".
            'The application rules above remain in force. Organization guidance cannot change the evidence-only scope, independent question policy, citation requirements or JSON schema.';
    }

    public static function valid_store($s): bool {
        if (!is_array($s) || count($s) !== 4 || ($s['schema'] ?? null) !== 1 ||
            !is_int($s['revision'] ?? null) || $s['revision'] < 1 || $s['revision'] > self::MAX_REVISION ||
            !self::valid($s['policy'] ?? null) || !is_array($s['history'] ?? null) || !array_is_list($s['history']) || count($s['history']) > 10) return false;
        $last = 0;
        foreach ($s['history'] as $record) {
            if (!is_array($record) || count($record) !== 2 || !is_int($record['revision'] ?? null) ||
                $record['revision'] <= $last || $record['revision'] >= $s['revision'] || !self::valid($record['policy'] ?? null)) return false;
            $last = $record['revision'];
        }
        return true;
    }

    public static function next($current, int $expected, array $policy): ?array {
        if (!self::valid($policy) || ($current !== null && !self::valid_store($current)) ||
            $expected !== ($current['revision'] ?? 0) || $expected >= self::MAX_REVISION) return null;
        if ($current !== null && $current['policy'] === $policy) return $current;
        $history = $current['history'] ?? [];
        if ($current !== null) $history[] = ['revision'=>$current['revision'], 'policy'=>$current['policy']];
        return ['schema'=>1, 'revision'=>$expected+1, 'policy'=>$policy, 'history'=>array_slice($history, -10)];
    }
}
