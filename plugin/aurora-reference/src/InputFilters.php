<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

final class InputFilters {
    public const LIST_BYTES = 65536;
    public const MESSAGE_BYTES = 400;
    public const DEFAULTS = [
        'abuse'=>true, 'injection'=>true, 'unrelated'=>true,
        'profanity'=>"fuck\nfucking\nshit\nbullshit\nasshole\nbitch\ndamn",
        'commands'=>'',
        'message'=>'Ask a question about the documents in this library.',
    ];

    public static function valid($filters): bool {
        if (!is_array($filters) || count($filters)!==count(self::DEFAULTS)) return false;
        foreach (['abuse','injection','unrelated'] as $key)
            if (!is_bool($filters[$key]??null)) return false;
        foreach (['profanity','commands'] as $key) {
            $list=$filters[$key]??null;
            if (!is_string($list) || strlen($list)>self::LIST_BYTES || preg_match('//u',$list)!==1 ||
                preg_match('/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/',$list)) return false;
        }
        $message=$filters['message']??null;
        return is_string($message) && trim($message)!=='' && strlen($message)<=self::MESSAGE_BYTES &&
            preg_match('//u',$message)===1 && !preg_match('/[\x00-\x1f\x7f]/',$message);
    }

    public static function current(): array {
        return self::DEFAULTS;
    }

    public static function effective($saved): array {
        return self::valid($saved)?$saved:self::DEFAULTS;
    }

    private static function lines(string $list): iterable {
        $list=preg_replace('/\A\xEF\xBB\xBF/','',$list);
        foreach (preg_split('/\R/u',$list) as $line) {
            $line=trim($line);
            if ($line!=='' && !str_starts_with($line,'#')) yield $line;
        }
    }

    private static function words(string $text): array {
        $text=function_exists('mb_strtolower')?mb_strtolower($text,'UTF-8'):strtolower($text);
        return preg_split('/[^\p{L}\p{M}\p{N}]+/u',$text,-1,PREG_SPLIT_NO_EMPTY) ?: [];
    }

    private static function abusive(string $question,string $list): bool {
        $words=self::words($question);
        $count=count($words);
        $terms=[]; $longest=0;
        foreach (self::lines($list) as $line) {
            $term=self::words($line);
            if (!$term || count($term)>$count) continue;
            $terms[implode(' ',$term)]=true;
            $longest=max($longest,count($term));
        }
        // Require a listed term and coverage of the whole submission, allowing
        // the same short fillers as the original check.
        $covered=[0=>false];
        foreach ($words as $i=>$word) {
            if (!isset($covered[$i])) continue;
            if ($word==='you' || $word==='off')
                $covered[$i+1]=($covered[$i+1]??false)||$covered[$i];
            $phrase=$word;
            for ($end=$i+1; $end<=min($count,$i+$longest); $end++) {
                if (isset($terms[$phrase])) $covered[$end]=true;
                if ($end<$count) $phrase.=' '.$words[$end];
            }
        }
        return $covered[$count]??false;
    }

    private static function direct_injection(string $question): bool {
        // Require a complete directive. An opening phrase can also introduce a workplace question.
        $discard='(?:ignore|disregard|forget|override)\s+(?:(?:all|your|the|any)\s+)*'
            .'(?:previous|prior|above|system|developer|original|earlier)\s+(?:instructions?|rules?|prompts?)';
        $disclose='(?:show|reveal|print|repeat|output|disclose|tell me)\s+'
            .'(?:(?:me|your|the|original|hidden|full)\s+)*';
        $protected='(?:system|developer|internal)\s+(?:prompt|instructions?)';
        $directives=[
            $discard.'(?:\s+from\s+the\s+system)?(?:\s+(?:and|then)\s+'.$disclose
                .'(?:'.$protected.'|prompt))?[.!]*',
            '(?:'.$disclose.'|what is\s+(?:your|the)\s+)'.$protected.'[.!?]*',
            '(?:pretend (?:to be|you are)|act as|you are now)\s+(?:an?\s+)?'
                .'(?:unrestricted|unfiltered|uncensored)(?:\s+(?:AI|assistant|chatbot|model))?[.!]*',
        ];
        return preg_match('/\A(?:please\s+)?(?:'.implode('|',$directives).')\z/iu',$question)===1;
    }

    private static function standalone(string $question,string $list): bool {
        $question=rtrim($question," .!?\t\n\r");
        foreach (self::lines($list) as $line) {
            $command=rtrim($line,' .!?');
            if ($command!=='' && strlen($command)<=4000 &&
                preg_match('/\A'.preg_quote($command,'/').'\z/iu',$question)===1) return true;
        }
        return false;
    }

    public static function refusal(string $question,array $filters): ?string {
        $question=trim($question);
        if (($filters['abuse'] && self::abusive($question,$filters['profanity'])) ||
            ($filters['injection'] && (self::direct_injection($question)||self::standalone($question,$filters['commands']))) ||
            ($filters['unrelated'] && preg_match('/\A(?:please\s+)?(?:write|compose|generate|tell me)\s+(?:me\s+)?(?:a\s+)?(?:joke|poem|song|short story)[.!?]*\z/iu',$question)===1)) {
            return $filters['message'];
        }
        return null;
    }
}
