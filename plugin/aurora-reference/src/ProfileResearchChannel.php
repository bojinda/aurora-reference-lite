<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** Inactive internal client. No route registration, key provisioning or endpoint
 * configuration here. Only trusted server bootstrap may supply the socket/key.
 */
final class ProfileResearchChannel {
    private const DOMAIN="tcrc-profile-channel-v1\0";
    private const MAX=512000;
    public const UNIX_SOCKET_PATH_LIMIT=107;
    public const SESSION_SECONDS=540;
    public const EXTENDED_SECONDS=1020;
    private const PROVIDER_BODY_MAX=128000; // legacy published route
    private const PROVIDER_ENVELOPE_ALLOWANCE=4096;
    private const PHASES=['before_reserve','before_count','before_claim','before_disclosure'];
    private $stream=null;
    private string $key='';
    private string $session='';
    private float $deadline;
    private int $sendSeq=0;
    private int $receiveSeq=0;
    private bool $closed=false;
    private int $frameLimit=12;

    public static function semantic_schedule(array $config):array {
        $schedule=[];
        foreach (['protection','refinement'] as $task) {
            if (($config['semantic_'.$task]??'off')==='on') $schedule[]=$task;
        }
        return $schedule;
    }

    public static function session_seconds(array $config):int {
        return self::semantic_schedule($config) ? self::EXTENDED_SECONDS : self::SESSION_SECONDS;
    }

    private static function check(bool $ok):void {
        if(!$ok)throw new \RuntimeException('Private research channel unavailable.');
    }
    private static function now():float {return hrtime(true)/1e9;}
    private static function keys($v,array $k):bool {
        return is_array($v)&&count($v)===count($k)&&!array_diff(array_keys($v),$k);
    }
    private function mac(string $data):string {return hash_hmac('sha256',self::DOMAIN.$data,$this->key,true);}
    private function wait(bool $read,float $end):void {
        self::check(!$this->closed&&is_resource($this->stream));
        $left=min($end,$this->deadline)-self::now();self::check($left>0);
        $r=$read?[$this->stream]:[];$w=$read?[]:[$this->stream];$e=[];
        $s=(int)$left;$us=(int)(($left-$s)*1000000);
        self::check(@stream_select($r,$w,$e,$s,$us)===1);
        self::check(self::now()<min($end,$this->deadline));
    }
    private function read(int $size,float $end):string {
        $out='';while(strlen($out)<$size){
            $this->wait(true,$end);
            $v=@fread($this->stream,min(65536,$size-strlen($out)));
            self::check(is_string($v)&&($v!==''||!feof($this->stream)));$out.=$v;
        }
        self::check(self::now()<min($end,$this->deadline));return $out;
    }
    private function write(string $bytes,float $end):void {
        $offset=0;while($offset<strlen($bytes)){
            $this->wait(false,$end);$n=@fwrite($this->stream,substr($bytes,$offset,65536));
            self::check(is_int($n)&&$n>=0);$offset+=$n;
        }
        self::check(self::now()<min($end,$this->deadline));
    }
    private function __construct(string $path,string $key,int $seconds=self::SESSION_SECONDS){
        $this->deadline=self::now()+$seconds;
        if($seconds===self::EXTENDED_SECONDS)$this->frameLimit=16;
        self::check(strlen($key)===32 && strlen($path)<=self::UNIX_SOCKET_PATH_LIMIT &&
            preg_match('~\A/[a-zA-Z0-9_./-]+\z~D',$path)===1);
        $this->key=$key;
        try{
            $timeout=min(5.0,(float)$seconds);
            $end=self::now()+$timeout;
            $this->stream=@stream_socket_client('unix://'.$path,$errno,$errstr,$timeout,STREAM_CLIENT_CONNECT);
            self::check(is_resource($this->stream)&&stream_set_blocking($this->stream,false));
            $client=random_bytes(32);$this->write($client,$end);$hello=$this->read(64,$end);
            $this->session=$client.substr($hello,0,32);
            self::check(hash_equals($this->mac('S'.$this->session),substr($hello,32)));
            $this->write($this->mac('A'.$this->session),$end);
            self::check(hash_equals($this->mac('K'.$this->session),$this->read(32,$end)));
        }catch(\Throwable $e){$this->close();throw new \RuntimeException('Private research channel unavailable.');}
    }
    private static function encode($value):string {
        return json_encode($value,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_LINE_TERMINATORS);
    }
    public static function published_request_fits(array $initial):bool {
        // Check the complete initial frame and bound the provider body before
        // opening the socket. The model gets a projection of the evidence as a
        // nested JSON string. Count the entire evidence, including its metadata,
        // with that same escaping, plus the exact saved instructions and room
        // for the fixed request fields, answer schema and up to 12 handles.
        $evidenceAndQuestion=self::encode(['evidence'=>$initial['evidence'],'question'=>$initial['question']]);
        $instructions=AnswerPolicy::compose($initial['policy']['saved_policy']['policy']);
        return strlen(self::encode($initial))<=self::MAX &&
            strlen(self::encode($evidenceAndQuestion))+strlen(self::encode($instructions))+
            self::PROVIDER_ENVELOPE_ALLOWANCE+max(0,count($initial['evidence']['evidence'])-12)*24<=self::PROVIDER_BODY_MAX;
    }
    private function send(string $kind,array $value,float $end):void {
        $body=self::encode($value);
        self::check(in_array($kind,['I','R'],true)&&$this->sendSeq<$this->frameLimit&&strlen($body)>0&&strlen($body)<=self::MAX);
        $header=$kind.pack('NN',$this->sendSeq,strlen($body));
        $this->write($header.$body.$this->mac('F'.$this->session.'C'.$header.$body),$end);++$this->sendSeq;
    }
    private function receive():array {
        $header=$this->read(9,$this->deadline);$kind=$header[0];$v=unpack('Nseq/Nsize',substr($header,1));
        self::check(in_array($kind,['C','F','D'],true)&&$v['seq']===$this->receiveSeq&&$this->receiveSeq<$this->frameLimit&&$v['size']>0&&$v['size']<=self::MAX);
        $body=$this->read($v['size'],$this->deadline);$tag=$this->read(32,$this->deadline);
        self::check(hash_equals($this->mac('F'.$this->session.'S'.$header.$body),$tag));++$this->receiveSeq;
        if($kind==='D')return [$kind,$body];
        $decoded=json_decode($body,true,32,JSON_THROW_ON_ERROR);self::check(is_array($decoded));return [$kind,$decoded];
    }
    public static function poll(string $socket, string $key, string $kind, array $packet): array {
        $channel=new self($socket,$key,3);
        try {
            $channel->send($kind,$packet,self::now()+3);
            return $channel->receive();
        } finally {
            $channel->close();
        }
    }

    public static function polled_result(array $value, array $initial, ProfileResearchAuthority $authority): array {
        [$binding,$phase,$indexed]=$authority->stream_state();
        $evidence=$authority->selected_evidence();
        return self::final_result($value,array_replace($initial,['evidence'=>$evidence]),
            $binding,$phase,$indexed || $phase===0,$authority->indexed_disclosure_authorized());
    }

    private static function final_result(array $result,array $initial,?array $binding,int $phase,
                                         bool $indexed=false,bool $indexed_disclosure=false):array {
        $statuses=['settled','refused','withheld','reconcile','unconfirmed'];
        $disclosure=$indexed?$indexed_disclosure:$phase===count(self::PHASES);
        if(($indexed||$phase>=3))$statuses[]='settled_withheld';
        self::check(self::keys($result,['schema','request_id','status','binding','answer','citations','reason'])&&$result['schema']===2&&
            $result['request_id']===$initial['request_id']&&in_array($result['status'],$statuses,true));
        self::check(in_array($result['reason'],['none','paused','allowance','spending_limit','profile_changed','duplicate',
            'unavailable','embedding_query_limit','evidence_limit','site_daily_limit','query_policy_review_required',
            'funding_openai_not_authorized','funding_openai_project_changed','provider_funding_not_authorized',
            'semantic_diagnostic_invalid','semantic_prompt_invalid','semantic_diagnostic_unconfirmed','semantic_diagnostic_limit',
            'semantic_protection_does_not_fit','semantic_refinement_does_not_fit','semantic_count_unavailable',
            'openai_embedding_model_unavailable',
            'semantic_provider_unavailable','input_count_unavailable','provider_unavailable','provider_incomplete',
            'provider_refusal','provider_failed','provider_cancelled'],true)&&
            (($result['status']==='settled')===($result['reason']==='none'))&&($result['reason']!=='duplicate'||$result['status']==='unconfirmed'));
        if($result['status']==='refused')self::check(!$disclosure);
        if($result['status']!=='settled'){
            self::check($result['binding']===null&&$result['answer']===null&&$result['citations']===[]);return $result;
        }
        self::check($disclosure&&$binding!==null&&$result['binding']===$binding);
        $expected=[];$handles=[];foreach($initial['evidence']['evidence'] as $i=>$source){
            $handle='E'.($i+1);$handles[]=$handle;$expected[]=['handle'=>$handle,'citation_id'=>$source['citation_id'],'excerpt_sha256'=>$source['excerpt_sha256']];
        }
        self::check(is_array($result['citations'])&&array_is_list($result['citations'])&&count($result['citations'])===count($expected));
        foreach($expected as $i=>$source){
            $actual=$result['citations'][$i];self::check(self::keys($actual,array_keys($source)));
            foreach($source as $k=>$v)self::check($actual[$k]===$v);
        }
        $answer=$result['answer'];self::check(self::keys($answer,['status','claims'])&&in_array($answer['status'],['answer','insufficient_evidence'],true)&&
            is_array($answer['claims'])&&array_is_list($answer['claims'])&&count($answer['claims'])<=12&&(($answer['status']==='answer')===($answer['claims']!==[])));
        foreach($answer['claims'] as $claim){
            self::check(self::keys($claim,['text','citations'])&&is_string($claim['text'])&&trim($claim['text'])!==''&&strlen($claim['text'])<=16000&&
                strpos($claim['text'],"\0")===false&&preg_match('//u',$claim['text'])===1&&preg_match_all('/./us',$claim['text'])<=4000&&is_array($claim['citations'])&&array_is_list($claim['citations'])&&count($claim['citations'])>0&&count($claim['citations'])<=count($handles));
            $seen=[];foreach($claim['citations'] as $h){self::check(is_string($h)&&in_array($h,$handles,true)&&!in_array($h,$seen,true));$seen[]=$h;}
        }
        return $result;
    }
    /** Dedicated operator socket/key only. No browser-controlled destination or raw frames. */
    private function close():void {
        $this->closed=true;$this->key='';$this->session='';if(is_resource($this->stream))fclose($this->stream);$this->stream=null;
    }
    public function __debugInfo():array {return ['state'=>'private research channel'];}
    public function __serialize():array {throw new \RuntimeException('Private research channel unavailable.');}
    public function __unserialize(array $data):void {throw new \RuntimeException('Private research channel unavailable.');}
    private function __clone(){}
}

/** Fixed private channel paths and the shared root-owned key reader. */
