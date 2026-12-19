<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

// Versioned installation configuration. Presets are labels, never grants.
final class Organization {
    public const SCHEMA = 3;
    public const OPTION = 'tcrc_ca_organization';
    public const PRESETS = [
        'union'=>['label'=>'Union / labour relations','title'=>'Contract Assistant','subtitle'=>'Collective agreement research','collection_label'=>'Collective agreement'],
        'business'=>['label'=>'Business / organizational knowledge','title'=>'Knowledge Assistant','subtitle'=>'Organizational knowledge research','collection_label'=>'Knowledge collection'],
        'custom'=>['label'=>'Custom organization','title'=>'Aurora Reference','subtitle'=>'Document research','collection_label'=>'Document collection'],
    ];
    public const LABELS = ['title','subtitle','collection_label'];
    private const FIELDS = ['schema_version','preset','collections','terminology','header_icon','presentation','input_filters'];
    public const PRESENTATION_LIMITS = ['notice'=>400, 'welcome'=>1600, 'disclaimer'=>300, 'contact'=>512, 'link_text'=>120, 'unavailable_message'=>400, 'limit_message'=>400];

    public static function representative_href(string $contact): ?string {
        if ($contact === '') return '';
        if (preg_match('~\Ahttps?://~i', $contact)) {
            return filter_var($contact, FILTER_VALIDATE_URL) !== false ? $contact : null;
        }

        $query = null;
        $recipient = $contact;
        if (strncasecmp($contact, 'mailto:', 7) === 0) {
            $address = substr($contact, 7);
            if (str_starts_with($address, '//') ||
                preg_match('~[\x00-\x20\x7f#<>"\\\\]|%(?![a-f0-9]{2})~i', $address) ||
                preg_match('/[\x00-\x1f\x7f]/', rawurldecode($address))) return null;
            [$recipient, $query] = array_pad(explode('?', $address, 2), 2, null);
            if ($query !== null && !preg_match('/\A(?:subject|body)=[^&]*(?:&(?:subject|body)=[^&]*)*\z/i', $query)) return null;
            $recipient = rawurldecode($recipient);
        }
        if (filter_var($recipient, FILTER_VALIDATE_EMAIL) === false) return null;

        // Escape address characters that could otherwise start a URI query or fragment.
        $at = strrpos($recipient, '@');
        return 'mailto:'.rawurlencode(substr($recipient, 0, $at)).'@'.rawurlencode(substr($recipient, $at + 1))
            .($query === null ? '' : '?'.$query);
    }

    private static function valid_presentation($values): bool {
        if(!is_array($values)||array_diff_key($values,self::PRESENTATION_LIMITS))return false;
        foreach($values as $key=>$value){
            if(!is_string($value)||strlen($value)>self::PRESENTATION_LIMITS[$key]||
                preg_match('//u',$value)!==1||preg_match('/[\x00-\x08\x0b-\x1f\x7f]/',$value))return false;
        }
        return strpbrk($values['link_text']??'', "\n\t")===false &&
            self::representative_href($values['contact']??'')!==null;
    }

    private static function lines(string $value):array {
        return $value===''?[]:explode("\n",$value);
    }
    private static function normalize_spacing(string $value): string {
        return trim(preg_replace('/\p{Zs}+/u', ' ', $value) ?? $value);
    }
    private static function background_text($value): bool {
        return self::text($value,100) && !preg_match('/[\p{C}\p{Zl}\p{Zp}]/u', $value);
    }
    private static function valid_research(array $p): bool {
        $terms = $p['terminology'] ?? '';
        if (!is_string($terms) || strlen($terms)>4096) return false;
        $seen = [];
        foreach (self::lines($terms) as $line) {
            $parts = explode('|',$line);
            if (count($parts)!==2 || !self::background_text($parts[0]) || !self::background_text($parts[1]) ||
                is_numeric($parts[0]) || isset($seen[strtolower($parts[0])])) return false;
            $seen[strtolower($parts[0])] = true;
        }
        return true;
    }
    public static function question_terms(array $p,string $question):array {
        $question = self::normalize_spacing($question);
        $entries = [];
        foreach (self::lines($p['terminology'] ?? '') as $line) {
            [$term, $meaning] = array_map([self::class, 'normalize_spacing'], explode('|', $line, 2));
            if ($term !== '' && $meaning !== '' && !is_numeric($term)) {
                $entries[] = [$term, $meaning, preg_match_all('/./u', $term)];
            }
        }
        // Longer phrases claim their own occurrences first. Match against the
        // unmasked text so the word boundaries stay the same for every term.
        usort($entries, static fn($a, $b) => $b[2] <=> $a[2]);
        $occupied = str_repeat('0', strlen($question));
        $matched = [];
        foreach ($entries as [$term, $meaning]) {
            $pattern = '/(?=(?<![\pL\pN_])('.preg_quote($term, '/').')(?![\pL\pN_]))/iu';
            preg_match_all($pattern, $question, $hits, PREG_OFFSET_CAPTURE);
            foreach ($hits[1] ?? [] as [$occurrence, $offset]) {
                $length = strlen($occurrence);
                if (str_contains(substr($occupied, $offset, $length), '1')) continue;
                $occupied = substr_replace($occupied, str_repeat('1', $length), $offset, $length);
                $matched[$term] = $meaning;
            }
        }
        return $matched;
    }
    public static function defaults(): array {
        $labels=array_intersect_key(self::PRESETS['custom'],array_flip(self::LABELS));
        return ['schema_version'=>self::SCHEMA,'preset'=>'custom','terminology'=>'']+$labels+[
            'collections'=>[],
        ];
    }
    private static function text($v,int $max): bool {
        return is_string($v)&&$v!==''&&$v===trim($v)&&strlen($v)<=$max&&preg_match('//u',$v)===1&&preg_match('/[<>\x00-\x1f\x7f]/u',$v)===0;
    }
    public static function valid_icon($icon): bool {
        return is_array($icon) && count($icon) === 2 && in_array($icon['source'] ?? '', ['default','site','media'], true)
            && is_int($icon['image'] ?? null)
            && ($icon['source'] === 'media' ? $icon['image'] > 0 : $icon['image'] === 0);
    }

    public static function retired_rules($stored): bool {
        if (!is_array($stored) || !array_key_exists('research_rules',$stored)) return false;
        $saved=$stored['research_rules'];
        return !is_array($saved) || count($saved)!==2 ||
            ($saved['enabled']??null)!==false || ($saved['entries']??null)!==[];
    }

    public static function read($stored): ?array {
        if (!is_array($stored) || self::retired_rules($stored)) return null;
        unset($stored['research_rules']);
        if (in_array($stored['schema_version'] ?? null, [1,2], true)) {
            // The predecessor stored identity, role and automatic context alongside the library.
            $stored = array_intersect_key($stored, array_flip([...self::FIELDS,...self::LABELS]));
            $stored['schema_version'] = self::SCHEMA;
            $stored['terminology'] ??= '';
            if (is_array($stored['presentation'] ?? null))
                $stored['presentation'] = array_intersect_key($stored['presentation'], self::PRESENTATION_LIMITS);
        }
        return self::valid($stored) ? $stored : null;
    }

    public static function valid($p): bool {
        if(is_array($p)&&array_key_exists('presentation',$p)&&!self::valid_presentation($p['presentation']))return false;
        if(!is_array($p)||!self::valid_research($p)||(isset($p['header_icon'])&&!self::valid_icon($p['header_icon']))||($p['schema_version']??null)!==self::SCHEMA||!is_string($p['preset']??null)||!isset(self::PRESETS[$p['preset']])||array_diff(array_keys($p),[...self::FIELDS,...self::LABELS]))return false;
        foreach(self::LABELS as $key)if(!self::text($p[$key]??null,$key==='subtitle'?160:100))return false;
        $c=$p['collections']??null;
        if(!is_array($c)||!array_is_list($c)||count($c)>32)return false;
        $ids=[];
        foreach($c as $v){
            if(!is_array($v)||count($v)!==2||!is_string($v['id']??null)||!preg_match('/^[a-z0-9][a-z0-9_-]{0,63}$/D',$v['id'])||!self::text($v['label']??null,120)||str_contains($v['label'],'|')||in_array($v['id'],$ids,true))return false;
            $ids[]=$v['id'];
        }
        return true;
    }
}
