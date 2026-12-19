<?php
namespace TCRC\ContractAssistant;

defined('ABSPATH') || exit;

/** A short-lived browser principal for the shared published library. */
final class GuestResearch {
    private const LIFETIME = 8 * HOUR_IN_SECONDS;
    private const CLEANUP = 'aurora_reference_guest_cleanup';

    public static function schedule_cleanup(): void {
        if (!wp_next_scheduled(self::CLEANUP)) wp_schedule_single_event(time() + MINUTE_IN_SECONDS, self::CLEANUP);
    }

    public static function cleanup(): void {
        if (!BackendSetup::packaged()) return;
        $result = BackendSetup::provider_control(['action'=>'guest-cleanup']);
        if (!empty($result['pending']) || ($result['error'] ?? null) === 'accounting_busy') self::schedule_cleanup();
    }

    private static function cookie_name(): string {
        return '__Host-aurora-guest-' . COOKIEHASH;
    }

    private static function proof(string $purpose, string $value, string $epoch): string {
        return hash_hmac('sha256', wp_json_encode([
            'aurora-guest-1', $purpose, home_url(), TCRC_CA_BACKEND_RELEASE, $epoch, $value,
        ]), wp_salt('auth'));
    }

    private static function ticket(): ?array {
        if (is_user_logged_in() || !BackendSetup::site() || !WebsiteSettings::guests()) return null;
        $epoch = WebsiteSettings::current()['guest_epoch'] ?? '';
        $cookie = wp_unslash($_COOKIE[self::cookie_name()] ?? null);
        if (!is_string($cookie) || !preg_match('/\A([a-f0-9]{32})\.([1-9][0-9]{8,11})\.([a-f0-9]{64})\z/D', $cookie, $parts))
            return null;
        $expires = (int) $parts[2];
        if ($expires <= time() || $expires > time() + self::LIFETIME ||
            !hash_equals(self::proof('ticket', $parts[1].'.'.$parts[2], $epoch), $parts[3])) return null;
        // Negative values are reserved for ephemeral research subjects. WP user IDs are positive.
        return ['id'=>-1-(int) hexdec(substr($parts[1], 0, 15)), 'cookie'=>$cookie, 'epoch'=>$epoch];
    }

    public static function id(): int {
        return self::ticket()['id'] ?? 0;
    }

    public static function session(): string {
        $ticket = self::ticket();
        return $ticket ? self::proof('session', $ticket['cookie'], $ticket['epoch']) : '';
    }

    public static function verify(string $nonce): bool {
        $ticket = self::ticket();
        return $ticket && hash_equals('g.'.self::proof('csrf', $ticket['cookie'], $ticket['epoch']), $nonce);
    }

    public static function network_key(): ?string {
        $address = wp_unslash($_SERVER['REMOTE_ADDR'] ?? null);
        if (!is_string($address) || !filter_var($address, FILTER_VALIDATE_IP)) return null;
        $packed = inet_pton($address);
        if ($packed === false) return null;
        if (strlen($packed) === 16 && substr($packed, 0, 12) === str_repeat("\0", 10)."\xff\xff") {
            $packed = substr($packed, 12);
        }
        // Group IPv6 privacy addresses on the same /64. Never trust forwarded headers.
        return self::proof('network', bin2hex(substr($packed, 0, 8)), '');
    }

    public static function bootstrap(\WP_REST_Request $request) {
        $home = wp_parse_url(home_url());
        $origin = isset($home['scheme'], $home['host'])
            ? $home['scheme'].'://'.$home['host'].(isset($home['port']) ? ':'.$home['port'] : '') : '';
        if (!BackendSetup::site() || !WebsiteSettings::guests() || is_user_logged_in() ||
            $origin === '' || get_http_origin() !== $origin || $request->get_header('X-Aurora-Guest') !== 'start')
            return new \WP_Error('aurora_guest_unavailable', 'Visitor research is unavailable.', ['status'=>403]);

        $ticket = self::ticket();
        if ($ticket === null) {
            $epoch = WebsiteSettings::current()['guest_epoch'];
            $expires = time() + self::LIFETIME;
            $data = bin2hex(random_bytes(16)).'.'.$expires;
            $cookie = $data.'.'.self::proof('ticket', $data, $epoch);
            if (!setcookie(self::cookie_name(), $cookie, [
                'expires'=>$expires, 'path'=>'/', 'secure'=>true, 'httponly'=>true, 'samesite'=>'Strict',
            ])) return preview_unavailable();
            $ticket = ['cookie'=>$cookie, 'epoch'=>$epoch];
        }
        return rest_ensure_response(['nonce'=>'g.'.self::proof('csrf', $ticket['cookie'], $ticket['epoch'])]);
    }
}

add_action('aurora_reference_guest_cleanup', [GuestResearch::class, 'cleanup']);

/** Internal research identity. Management always uses the native WordPress user. */
function research_account(): int {
    return get_current_user_id() ?: GuestResearch::id();
}

function research_session(): string {
    return is_user_logged_in() ? wp_get_session_token() : GuestResearch::session();
}

function research_nonce(\WP_REST_Request $request): string {
    return $request->get_header(is_user_logged_in() ? 'X-WP-Nonce' : 'X-Aurora-Guest') ?? '';
}

function authorize_research_request(\WP_REST_Request $request) {
    if (!is_user_logged_in() && !GuestResearch::verify(research_nonce($request)))
        return new \WP_Error('tcrc_ca_login_required', 'Open the assistant to start or renew your session.', ['status'=>401]);
    return authorize('standard');
}
