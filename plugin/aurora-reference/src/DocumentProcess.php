<?php
namespace TCRC\ContractAssistant;
defined('ABSPATH') || exit;

/** Optional on-demand transport. Configuration is private/server-owned. No
 * browser input becomes a command argument, filesystem path or environment key.
 * Extraction runs only through the separately scheduled worker. */
final class DocumentProcess {
    const HEADER=480000;
    const UPLOAD=5*1024*1024;
    const ORIGINAL=16*1024*1024;

    private static function outside_web(string $path):bool {
        $real=realpath($path);if($real===false)return false;
        $document=wp_unslash($_SERVER['DOCUMENT_ROOT']??'');
        if (!is_string($document) || str_contains($document,"\0")) return false;
        foreach([ABSPATH,$document] as $base){
            if($base==='')continue;
            $root=realpath($base);if($root===false)return false;
            $root=rtrim($root,DIRECTORY_SEPARATOR);
            if($real===$root||str_starts_with($real,$root.DIRECTORY_SEPARATOR))return false;
        }
        return true;
    }
    private static function temp(?string $directory = null){
        if ($directory !== null) {
            if (!self::outside_web($directory)) return null;
            $path = $directory.'/stream-'.bin2hex(random_bytes(16));
            $stream = @fopen($path, 'x+b');
            if (!is_resource($stream)) return null;
            // Unlink before writing private bytes. The inherited descriptor
            // remains readable until all process handles close.
            $protected = chmod($path, 0600);
            $removed = unlink($path);
            if ($protected && $removed) return $stream;
            fclose($stream);
            return null;
        }
        $f=tmpfile();if(!is_resource($f))return null;
        $stat=fstat($f);$uri=stream_get_meta_data($f)['uri']??null;
        if(!is_array($stat)||($stat['mode']&0077)!==0||!is_string($uri)||!self::outside_web($uri)){fclose($f);return null;}
        return $f;
    }
    private static function write_all($f,string $s):bool {
        $offset=0;$size=strlen($s);
        while($offset<$size){$n=fwrite($f,substr($s,$offset,65536));if(!is_int($n)||$n<=0)return false;$offset+=$n;}
        return true;
    }
    public static function availability(): ?string {
        foreach (['proc_open', 'proc_get_status', 'proc_terminate', 'proc_close'] as $function) {
            if (!is_callable($function)) return 'php_process_unavailable';
        }
        $stream = self::temp();
        if (!is_resource($stream)) return 'python_probe_temp_unavailable';
        fclose($stream);
        return null;
    }
    /** Launch a fixed server-owned command and return its rewound output. */
    public static function run(array $command, string $cwd, float $seconds, $input = null,
                               array $environment = [], ?string $temp = null, $worker_lock = null) {
        foreach (['proc_open', 'proc_get_status', 'proc_terminate', 'proc_close'] as $function) {
            if (!is_callable($function)) return null;
        }
        if ($seconds<=0) return null;
        $deadline = hrtime(true) + (int)($seconds * 1_000_000_000);
        $output = self::temp($temp);
        if (!is_resource($output)) return null;
        $process = null;
        $ok = false;
        try {
            $environment += ['PATH' => '/usr/bin:/bin', 'LANG' => 'C.UTF-8'];
            if ($temp !== null) $environment['TMPDIR'] = $temp;
            $descriptors = [0 => $input ?? ['file','/dev/null','r'], 1 => $output, 2 => ['file','/dev/null','a']];
            if (is_resource($worker_lock)) $descriptors[3] = $worker_lock;
            if (is_array($worker_lock))
                foreach ($worker_lock as $index=>$lock) $descriptors[3+$index]=$lock;
            $process = @proc_open($command, $descriptors, $pipes, $cwd, $environment);
            if (!is_resource($process)) return null;
            do {
                $status = proc_get_status($process);
                if (!$status['running']) {
                    $ok = $status['exitcode'] === 0 && rewind($output);
                    return $ok ? $output : null;
                }
                usleep(20_000);
            } while (hrtime(true) < $deadline);
            return null;
        } catch (\Throwable $error) {
            return null;
        } finally {
            if (is_resource($process)) {
                if ($status['running'] ?? true) @proc_terminate($process, 9);
                @proc_close($process);
            }
            if (!$ok) fclose($output);
        }
    }
    public static function run_json(array $command, string $cwd, string $temp, array $request, $lock, int $response_bytes = 65536, int $seconds = 20, int $request_bytes = 512000): array {
        $input = self::temp($temp);
        if (!is_resource($input)) return ['error'=>'process_unavailable'];
        try {
            $json = wp_json_encode($request, JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
            if (!is_string($json) || strlen($json) > $request_bytes || !self::write_all($input, $json) ||
                !fflush($input) || !rewind($input)) return ['error'=>'process_unavailable'];
            $output = self::run($command, $cwd, $seconds, $input, [], $temp, $lock);
            if (!is_resource($output)) return ['error'=>'process_unavailable'];
            try {
                $raw = stream_get_contents($output, $response_bytes + 1);
                $result = is_string($raw) && strlen($raw) <= $response_bytes ? json_decode($raw, true) : null;
                return is_array($result) ? $result : ['error'=>'process_unavailable'];
            } finally { fclose($output); }
        } finally { fclose($input); }
    }

    public static function invoke(string $method,string $suffix,?array $meta=null,?string $data=null,$held_fence=null):?array {
        $fence=$held_fence ?? BackendSetup::document_fence();
        if (!is_resource($fence)) return null;
        try {
            $v=BackendSetup::config();
            return $v===null ? null : self::request($v,$method,$suffix,$meta,$data,null,$fence);
        } finally { if ($held_fence===null) fclose($fence); }
    }

    public static function migration_read(array $target,string $documents,?int $deadline=null,?string $restore=null): ?array {
        if (BackendSetup::migration_target(false,$restore)!==$target || !manage() || !self::outside_web($documents) || realpath($documents)!==$documents) return null;
        $release=$target['release'];
        $config=['python'=>$target['python'],'script'=>$release.'/knowledge/document_cli.py',
            'storage'=>$documents,'chunker'=>$release.'/contract_chunker.py','mode'=>'--read-archive'];
        $reply=self::request($config,'GET','/published-scopes',null,null,$deadline);
        return ($reply['code']??null)===200 ? $reply['data'] : null;
    }

    private static function request(array $v,string $method,string $suffix,?array $meta,?string $data,?int $deadline=null,$fence=null):?array {
        if(!in_array($method,['GET','POST'],true)||strlen($suffix)>80)return null;
        $data=$data??'';if(strlen($data)>self::UPLOAD)return null;
        $header=json_encode(['method'=>$method,'suffix'=>$suffix,'meta'=>$meta,'bytes'=>strlen($data)],JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
        if(!is_string($header)||strlen($header)>=(in_array($suffix,['/retrieve-published','/reopen-published','/published-original'],true)?64000:32768))return null;
        $input=null;$output=null;
        try{
            $temp = $v['temp'] ?? null;
            $input = self::temp($temp);
            if (!is_resource($input)) return null;
            if(!self::write_all($input,$header."\n")||!self::write_all($input,$data)||!fflush($input)||!rewind($input))return null;
            $output = self::run([$v['python'],'-I','-S','-B',dirname($v['script']).'/backend_python.py','entry','document_cli.py',$v['mode']??'--request',$v['storage'],$v['chunker']],
                dirname($v['script']), $deadline===null?15:($deadline-hrtime(true))/1_000_000_000, $input, [], $temp,$fence);
            if (!is_resource($output)) return null;
            $limit=str_ends_with($suffix,'/document-view')?24*1024*1024:self::HEADER;
            $line=fgets($output,$limit+1);
            if(!is_string($line)||!str_ends_with($line,"\n"))return null;
            $r=json_decode($line,true,32);
            if(!is_array($r)||count($r)!==2||!is_int($r['code']??null)||!is_array($r['data']??null))return null;
            if((($method==='GET' && str_ends_with($suffix,'/original')) ||
                ($method==='POST' && in_array($suffix,['/published-original','/library-original'],true))) && $r['code']===200){
                $count=$r['data']['bytes']??null;$digest=$r['data']['sha256']??null;
                if(!is_int($count)||$count<1||$count>self::ORIGINAL||!is_string($digest)||preg_match('/\A[a-f0-9]{64}\z/D',$digest)!==1)return null;
                $raw=stream_get_contents($output,$count+1);
                if(!is_string($raw)||strlen($raw)!==$count||!hash_equals($digest,hash('sha256',$raw)))return null;
                $r['original']=$raw;
            }elseif(fread($output,1)!=='')return null;
            return $r;
        }catch(\Throwable $e){return null;}
        finally{
            if(is_resource($input))fclose($input);
            if(is_resource($output))fclose($output);
        }
    }
}
