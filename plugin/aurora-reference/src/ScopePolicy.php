<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;
require_once __DIR__.'/Organization.php';

final class ScopePolicy {
    public const OPTION = 'tcrc_ca_scope_v1';
    public const POLICIES = ['grounded','reference_only'];

    public static function binding(array $profile): string {
        return hash('sha256', serialize(array_column($profile['collections'],'id')));
    }

    public static function empty(array $profile): array {
        return ['schema_version'=>2,'binding'=>self::binding($profile),
            'collections'=>array_map(static fn($c)=>['id'=>$c['id'],'enabled'=>false,'policy'=>'grounded'],$profile['collections']),
            'publish'=>false];
    }

    public static function valid($scope, array $profile): bool {
        if (!is_array($scope) || count($scope)!==4 || ($scope['schema_version']??null)!==2 ||
            ($scope['binding']??null)!==self::binding($profile) || !is_bool($scope['publish']??null) ||
            !is_array($scope['collections']??null) || !array_is_list($scope['collections']) ||
            count($scope['collections'])!==count($profile['collections'])) return false;
        foreach ($scope['collections'] as $i=>$row) {
            if (!is_array($row) || count($row)!==3 || ($row['id']??null)!==$profile['collections'][$i]['id'] ||
                !is_bool($row['enabled']??null) || !in_array($row['policy']??null,self::POLICIES,true)) return false;
        }
        return true;
    }

    /** Project the predecessor's explicit administrator grants, preserving source restrictions. */
    public static function read($stored, array $profile, array $original): ?array {
        if (self::valid($stored,$profile)) return $stored;
        if (!is_array($stored) || ($stored['schema_version']??null)!==1 || count($stored)!==4) return null;
        $standard = $original['standard_roles'] ?? null;
        $advanced = $original['advanced_roles'] ?? null;
        $identity = $original['identity'] ?? null;
        if (!self::legacy_roles($standard) || !self::legacy_roles($advanced,$standard) ||
            !is_string($identity) || !is_array($stored['collections']??null) || !array_is_list($stored['collections']) ||
            count($stored['collections'])!==count($profile['collections']) ||
            !is_array($stored['document_roles']??null) || count($stored['document_roles'])!==3) return null;
        sort($standard,SORT_STRING);
        sort($advanced,SORT_STRING);
        $binding = hash('sha256',serialize([$identity,$standard,$advanced,array_column($profile['collections'],'id')]));
        if (($stored['binding']??null)!==$binding) return null;
        foreach (['submit','review','publish'] as $duty)
            if (!self::legacy_roles($stored['document_roles'][$duty]??null)) return null;
        $scope = self::empty($profile);
        foreach ($stored['collections'] as $i=>$row) {
            if (!is_array($row) || count($row)!==3 || ($row['id']??null)!==$profile['collections'][$i]['id'] ||
                !self::legacy_roles($row['roles']??null,$standard) || !in_array($row['policy']??null,self::POLICIES,true))
                return null;
            $scope['collections'][$i] = ['id'=>$row['id'],'enabled'=>in_array(Policy::ADMIN,$row['roles'],true),
                'policy'=>$row['policy']];
        }
        $scope['publish'] = in_array(Policy::ADMIN,$stored['document_roles']['publish'],true);
        return $scope;
    }

    private static function legacy_roles($roles, ?array $allowed=null): bool {
        if (!is_array($roles) || !array_is_list($roles) || count($roles)>64) return false;
        foreach ($roles as $role) {
            if (!is_string($role) || !preg_match('/^[a-z][a-z0-9_-]{0,63}$/D',$role) || str_starts_with($role,'bbp_') ||
                ($allowed!==null && !in_array($role,$allowed,true))) return false;
        }
        return count(array_unique($roles))===count($roles);
    }

    public static function available(array $facts, ?array $profile, ?array $scope): array {
        if (!Policy::permits($facts, 'standard') || $profile === null || !self::valid($scope,$profile)) return [];
        $out = [];
        foreach ($scope['collections'] as $i=>$row)
            if ($row['enabled'] && $row['policy']==='grounded') $out[] = $profile['collections'][$i];
        return $out;
    }
}
