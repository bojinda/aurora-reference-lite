<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** Date transport and the empty-category predecessor citation record. */
final class ResearchDate {
    public const OPTION = 'tcrc_ca_applicability_v1';

    public static function defaults(): array {
        return ['schema_version'=>2, 'categories'=>[], 'date_enabled'=>true, 'date_label'=>'Date being researched'];
    }

    public static function valid($value): bool {
        return is_array($value) && count($value)===4 && ($value['schema_version']??null)===2 &&
            ($value['categories']??null)===[] && is_bool($value['date_enabled']??null) &&
            is_string($label=$value['date_label']??null) && $label!=='' && trim($label)===$label &&
            strlen($label)<=120 && preg_match('//u',$label)===1 && preg_match('/[<>|\x00-\x1f\x7f]/u',$label)===0;
    }

    public static function revision(array $config): string {
        return hash('sha256',json_encode([
            'schema_version'=>2, 'categories'=>[], 'date_enabled'=>$config['date_enabled'],
            'date_label'=>$config['date_label'],
        ],JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE|JSON_THROW_ON_ERROR));
    }

    public static function normalize($raw, array $config): ?array {
        $revision=self::revision($config);
        if($raw===null)return ['revision'=>$revision,'selections'=>[],'date'=>''];
        if(!is_array($raw) || count($raw)!==3 || ($raw['revision']??null)!==$revision ||
            ($raw['selections']??null)!==[] || !is_string($date=$raw['date']??null))return null;
        if($date!=='' && (!preg_match('/^([1-9][0-9]{3})-([0-9]{2})-([0-9]{2})$/D',$date,$parts) ||
                !checkdate((int)$parts[2],(int)$parts[3],(int)$parts[1])))return null;
        return ['revision'=>$revision,'selections'=>[],'date'=>$date];
    }

    public static function public_schema(array $config): array {
        return ['revision'=>self::revision($config),'date_label'=>$config['date_label']];
    }
}

function research_date_config(): ?array {
    $config=get_option(ResearchDate::OPTION,null);
    return ResearchDate::valid($config)?$config:null;
}
