<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

function library_defaults(): array {
    $profile=Organization::defaults();
    $profile['collections']=[['id'=>'library','label'=>'Document library']];
    $scope=ScopePolicy::empty($profile);
    $scope['collections'][0]['enabled']=true;
    $scope['publish']=true;
    return [Organization::OPTION=>$profile,ScopePolicy::OPTION=>$scope];
}

function scope_policy(): ?array {
    $original = get_option(Organization::OPTION,null);
    $profile = Organization::read($original);
    return $profile === null ? null : ScopePolicy::read(get_option(ScopePolicy::OPTION,null),$profile,$original);
}

function available_collections(array $facts): array {
    $scope=scope_policy();
    $id=library_id($scope);
    return array_values(array_filter(ScopePolicy::available($facts,organization(),$scope),static fn($row)=>$row['id']===$id));
}

/** Select a single existing namespace without rewriting archived source IDs. */
function library_id(?array $scope): ?string {
    if (!$scope || !$scope['collections']) return null;
    if (count($scope['collections']) === 1) return $scope['collections'][0]['id'];
    $enabled=array_values(array_filter($scope['collections'],static fn($row)=>$row['enabled']));
    return count($enabled)===1 && $enabled[0]['policy']==='grounded' ? $enabled[0]['id'] : null;
}
