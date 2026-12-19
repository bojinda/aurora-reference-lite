<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** Shared validation and formatting for accounting administration. */
final class UsageAdmin {
    public const MESSAGES=[
        'saved'=>'Accounting action accepted. Review the saved values below.',
        'not_accepted'=>'The action was not confirmed. Refresh and reconcile the saved state before making a new submission. Do not assume that no change occurred.',
        'invalid_advanced_reserve'=>'The protected advanced reserve cannot exceed the total dollar ceiling.',
        'number'=>'Enter whole-number limits within the displayed ranges. A blank daily limit is allowed only where indicated.',
        'money'=>'Enter a valid USD amount from 0 to 1,000,000, with at most six decimal places.',
        'mode'=>'Choose an enabled or disabled value for each mode.',
        'confirm'=>'Explicit confirmation is required.',
        'stale_control'=>'Spending controls changed after this form was loaded. Refresh and review the saved values before submitting again.',
        'stale_policy'=>'Query limits changed after this form was loaded. Refresh and review the saved values before submitting again.',
        'profile'=>'The organization profile changed or is unavailable. Refresh and review before submitting again.',
        'revision'=>'The form revision is invalid. Refresh before submitting again.',
        'mode_disabled'=>'Standard research is disabled. Review the global limits first.',
        'global_limit'=>'The dollar or token ceiling is zero. Configure a positive allocation before resuming.',
        'dollar_limit'=>'The remaining dollar allocation cannot admit even a minimum request.',
        'token_limit'=>'The remaining token allocation cannot admit even a minimum request.',
        'advanced_reserve'=>'The protected advanced reserve leaves insufficient standard capacity.',
        'accounting_fault'=>'Accounting is stopped because of a fault. Review and reconcile the ledger before resuming.',
        'control_operation_conflict'=>'This operation ID has already been used with different settings. Refresh and reconcile the saved state.',
        'policy_operation_conflict'=>'This operation ID has already been used with different query limits. Refresh and reconcile the saved state.',
    ];
    public const SERVICE_REFUSALS=['invalid_advanced_reserve','stale_control','stale_policy','mode_disabled','global_limit','dollar_limit','token_limit','advanced_reserve','accounting_fault','control_operation_conflict','policy_operation_conflict'];
    public const EDITABLE_REFUSALS=['invalid_advanced_reserve','number','money','mode','confirm'];
    public static function message(string $reason):string{return self::MESSAGES[$reason]??self::MESSAGES['not_accepted'];}
    public static function outcome(string $reason):string {
        if($reason==='saved')return 'accepted';
        return in_array($reason,self::EDITABLE_REFUSALS,true)?'rejected':'reconcile';
    }
    public static function bounded($value,int $max,bool $blank=false): ?int {
        if($blank&&$value==='')return null;
        if(!is_string($value)||!preg_match('/^(?:0|[1-9][0-9]{0,15})$/D',$value)||strlen($value)>strlen((string)$max)||(int)$value>$max)throw new \InvalidArgumentException('number');
        return (int)$value;
    }
    public static function money($value): int {
        if(!is_string($value)||!preg_match('/^(0|[1-9][0-9]{0,6})(?:\.([0-9]{1,6}))?$/D',$value,$m))throw new \InvalidArgumentException('money');
        $n=(int)$m[1]*1000000+(int)str_pad($m[2]??'',6,'0');
        if($n>1000000000000)throw new \InvalidArgumentException('money');return $n;
    }
    public static function zero():array{return ['daily'=>0,'monthly'=>0];}
    public static function profile_revision(array $profile):string{return hash('sha256',wp_json_encode($profile));}
    public static function format_money(int $micro):string {
        if($micro<0)throw new \InvalidArgumentException('money');
        // Keep sub-cent spending and balances exact. Formatting never changes
        // ledger precision and uses no floating-point arithmetic or rounding.
        $whole=preg_replace('/\B(?=(\d{3})+(?!\d))/',',',(string)intdiv($micro,1000000));
        $fraction=rtrim(str_pad((string)($micro%1000000),6,'0',STR_PAD_LEFT),'0');
        return '$'.$whole.'.'.str_pad($fraction,2,'0');
    }
    public static function money_input(int $micro):string {
        $fraction=rtrim(str_pad((string)($micro%1000000),6,'0',STR_PAD_LEFT),'0');
        return intdiv($micro,1000000).'.'.str_pad($fraction,2,'0');
    }
}
