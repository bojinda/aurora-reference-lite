<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** Historical model identifier validation for existing accounting records. */
final class ModelAdmin {
    public static function model_id($v):bool {return is_string($v)&&preg_match('/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/D',$v)===1&&!str_starts_with($v,'sk-');}
}
