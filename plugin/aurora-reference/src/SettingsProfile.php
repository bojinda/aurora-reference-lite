<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

/* Compatibility adapter used only by the existing private backup workflow. */
final class SettingsProfile {
    private const OPTIONS = [Organization::OPTION, ScopePolicy::OPTION, ResearchDate::OPTION,
        AnswerPolicy::OPTION, Planning::PROVIDER_OPTION, Planning::BUDGET_OPTION, PublishedResearch::INDEXED_OPTION];
    private static function current(): array {
        $values = [];
        foreach ([...self::OPTIONS, wp_roles()->role_key] as $option) {
            clear_draft_option_cache($option);
            $values[$option] = get_option($option,null);
        }
        return $values;
    }

    private static function export(array $values): ?array {
        $original = $values[Organization::OPTION];
        $organization = Organization::read($original);
        if ($organization === null) return null;
        $scope = ScopePolicy::read($values[ScopePolicy::OPTION],$organization,$original);
        $context = $values[ResearchDate::OPTION];
        $model = Planning::provider($values[Planning::PROVIDER_OPTION] ?? Planning::provider_defaults());
        $limits = $values[Planning::BUDGET_OPTION] ?? Planning::budget_defaults();
        $answers = $values[AnswerPolicy::OPTION];
        if (($scope===null) || !ResearchDate::valid($context) ||
            $model === null || !Planning::valid_budget($limits) || ($answers !== null && !AnswerPolicy::valid_store($answers)))
            return null;
        $organization['input_filters'] = InputFilters::effective($organization['input_filters'] ?? null);
        if (($organization['header_icon']['source']??null) === 'media') unset($organization['header_icon']);
        return ['schema'=>1,'organization'=>$organization,'collection_access'=>$scope,'research_context'=>$context,
            'answer_instructions'=>$answers['policy'] ?? AnswerPolicy::defaults($organization['title']),
            'model_profiles'=>array_intersect_key($model,array_flip(['standard_model','advanced_model'])),
            'research_profile'=>PublishedResearch::INDEXED_DEFAULTS,'planning_limits'=>$limits];
    }

    /** Use the approved portable profile from options read in the source snapshot. */
    public static function migration_profile(callable $option): array {
        $values = [];
        foreach (self::OPTIONS as $name) $values[$name] = $option($name);
        $profile = self::export($values);
        if ($profile===null) throw new \RuntimeException('Migration source settings are invalid.');
        return $profile;
    }

    private static function migration_drafts(array $current, array $profile): array {
        if (is_array($profile) && Organization::retired_rules($profile['organization']??null))
            throw new \RuntimeException('Migration settings refused: retired_research_rules');
        if (is_array($profile['research_context']['categories']??null) && $profile['research_context']['categories']!==[])
            throw new \RuntimeException('Migration settings refused: retired_applicability');
        if (!is_array($profile) || count($profile)!==8 || ($profile['schema']??null)!==1 ||
            !is_array($profile['organization']??null) || !is_array($profile['model_profiles']??null) ||
            !is_array($profile['research_profile']??null) || !is_array($profile['collection_access']??null) ||
            array_diff(array_keys($profile['research_profile']),['model','evidence_budget','configuration']) ||
            !ResearchDate::valid($profile['research_context']??null) ||
            !Planning::valid_budget($profile['planning_limits']??null) ||
            !AnswerPolicy::valid($profile['answer_instructions']??null)) throw new \RuntimeException('Migration settings refused: invalid');
        $original = $profile['organization'];
        $next = Organization::read($original);
        $old_raw = $current[Organization::OPTION] ?? Organization::defaults();
        $old = Organization::read($old_raw);
        if ($next===null || ($next['header_icon']['source']??null)==='media' || $old===null) throw new \RuntimeException('Migration settings refused: invalid');
        if (array_key_exists('input_filters',$next)) {
            if (!InputFilters::valid($next['input_filters'])) throw new \RuntimeException('Migration settings refused: invalid');
        } elseif (array_key_exists('input_filters',$old)) {
            $next['input_filters']=$old['input_filters'];
        }
        if (!isset($next['header_icon']) && isset($old['header_icon'])) $next['header_icon']=$old['header_icon'];
        $scope = ScopePolicy::read($profile['collection_access'],$next,$original);
        if ($scope===null) throw new \RuntimeException('Migration settings refused: invalid');
        $context = $profile['research_context'];
        $models = $profile['model_profiles'];
        if (count($models)!==2 || array_diff(array_keys($models),['standard_model','advanced_model'])) throw new \RuntimeException('Migration settings refused: invalid');
        $provider = Planning::provider(array_replace(
            $current[Planning::PROVIDER_OPTION] ?? Planning::provider_defaults(),$models));
        $answers = $current[AnswerPolicy::OPTION];
        $next_answers = AnswerPolicy::next($answers,$answers['revision']??0,$profile['answer_instructions']);
        try {
            AnswerPolicy::compose($profile['answer_instructions']);
        } catch (\RuntimeException $error) { throw new \RuntimeException('Migration settings refused: invalid'); }
        if ($provider === null || $next_answers === null) throw new \RuntimeException('Migration settings refused: invalid');
        return [
            Organization::OPTION=>$next, ScopePolicy::OPTION=>$scope, ResearchDate::OPTION=>$context,
            AnswerPolicy::OPTION=>$next_answers, Planning::PROVIDER_OPTION=>$provider,
            Planning::BUDGET_OPTION=>$profile['planning_limits'], PublishedResearch::INDEXED_OPTION=>PublishedResearch::INDEXED_DEFAULTS,
        ];
    }

    public static function migration_changes(array $profile, callable $read, array $authority): array {
        $before = self::current();
        $original = $profile['organization']??null;
        $organization = Organization::read($original);
        if (PublishedResearch::retired_indexed_settings($profile['research_profile']??null))
            throw new \RuntimeException('The predecessor backup requires an OpenAI research configuration. Review and export a compatible settings profile in the previous release.');
        if (Organization::retired_rules($original))
            throw new \RuntimeException('Saved research rules are unsupported. Prepare a predecessor backup after reviewing and removing the rules.');
        if (!ResearchDate::valid($profile['research_context']??null))
            throw new \RuntimeException('The predecessor backup uses unsupported research categories.');
        $scope = $organization===null ? null : ScopePolicy::read($profile['collection_access']??null,$organization,$original);
        if ($scope===null) throw new \RuntimeException('The source collection policy is invalid.');
        $administrator = get_role(Policy::ADMIN);
        if ($administrator===null) throw new \RuntimeException('The destination administrator role is unavailable.');
        $fingerprint = SiteMigration::role_fingerprint($administrator->capabilities);
        $legacy = $authority['roles'][Policy::ADMIN]??null;
        $trusted = ($authority['administrator']??null)===$fingerprint ||
            (is_array($legacy) && ($legacy['role']??null)===$fingerprint);
        $research = $trusted && (isset($authority['administrator']) || ($legacy['standard']??false)===true);
        $issues=['collections'=>[], 'publish'=>$scope['publish']&&!$trusted];
        foreach ($scope['collections'] as &$row) {
            if ($row['enabled'] && !$research) {
                $issues['collections'][]=$row['id'];
                $row['enabled']=false;
            }
        }
        unset($row);
        $scope['publish'] = $scope['publish'] && $trusted;
        $profile['organization'] = $organization;
        $profile['collection_access'] = $scope;
        $publication=$read();
        $library=library_id($scope);
        if ($library===null || !is_array($publication['library_collections']??null) ||
            array_diff($publication['library_collections'],[$library]) || ($publication['retired_applicability']??false))
            throw new \RuntimeException('The backup library requires review in the predecessor. Preserve each source restriction and historical record.');
        return [$before,self::migration_drafts($before,$profile),$issues];
    }
}
