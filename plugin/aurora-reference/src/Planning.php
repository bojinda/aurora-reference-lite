<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

// Draft configuration only. These values never select an executing adapter in v0.3.
final class Planning {
    public const PROVIDER_OPTION = 'tcrc_ca_provider_plan_v1';
    public const BUDGET_OPTION = 'tcrc_ca_budget_plan_v1';
    public static function provider_defaults(): array {
        return ['provider'=>'openai','endpoint'=>'https://api.openai.com/v1','standard_model'=>'gpt-6.2-sol','advanced_model'=>'gpt-6.2-astra'];
    }
    public static function provider($p): ?array {
        if (!is_array($p) || count($p)!==4 || array_diff_key(self::provider_defaults(),$p)) return null;
        foreach ($p as $v) if (!is_string($v)) return null;
        if ($p['provider']!=='openai' || trim($p['endpoint'])!=='https://api.openai.com/v1') return null;
        $out=self::provider_defaults();
        foreach (['standard_model','advanced_model'] as $k) {
            $v=trim($p[$k]);
            if ($v!=='' && !preg_match('/^[A-Za-z0-9][A-Za-z0-9._:\/@+\-]{0,127}$/D',$v)) return null;
            $out[$k]=$v;
        }
        return $out;
    }
    // All USD values are integer cents, rates are cents per million tokens / 1k searches.
    public static function budget_defaults(): array {
        return ['allocation'=>5000,'officer_reserve'=>1000,'standard_queries'=>1000,'advanced_queries'=>100,
                'input_tokens'=>5000,'output_tokens'=>1000,'searches'=>1,
                'standard_input'=>200,'standard_output'=>1000,'advanced_input'=>800,'advanced_output'=>4000,
                'search_rate'=>250,'other_cost'=>0];
    }
    public const LIMITS = ['allocation'=>10000000,'officer_reserve'=>10000000,'standard_queries'=>100000,'advanced_queries'=>100000,
        'input_tokens'=>200000,'output_tokens'=>100000,'searches'=>20,'standard_input'=>1000000,'standard_output'=>1000000,
        'advanced_input'=>1000000,'advanced_output'=>1000000,'search_rate'=>1000000,'other_cost'=>10000000];
    public static function valid_budget($p): bool {
        if (!is_array($p) || count($p)!==count(self::LIMITS) || array_diff_key(self::LIMITS,$p)) return false;
        foreach (self::LIMITS as $k=>$max) if (!is_int($p[$k]) || $p[$k]<0 || $p[$k]>$max) return false;
        return $p['allocation']>0 && $p['officer_reserve']<=$p['allocation'];
    }
}
