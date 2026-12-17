# SimpliTV security

SimpliTV is a private home television application. The defaults support direct LAN use at `http://LOCAL_IP:8000`. Use the following deployment settings when making an installation reachable beyond the home network.

## First start

On a new installation, or one that still uses the factory password, SimpliTV prints a random setup code for `admin` in the server console. Complete setup using **Set up the initial administrator** on the sign-in page. The account can sign in after its password is configured. The code expires after 15 minutes, is invalidated after eight failed attempts, and is replaced when the server restarts. SQLite stores the code's hash. Restrict access to the server console and logs that collect its output.

Complete this setup before making a new installation accessible from the internet.

## Users

- Accounts are created by administrators. There is no public registration.
- Administrators can reset passwords and manage groups and permissions. Viewers who lose a password should contact their administrator.
- **Users → Account policies** lets administrators set a minimum length for new passwords. The initial minimum is 12 characters. SimpliTV checks new passwords against a local list of common values and stores bcrypt hashes. Inputs may contain up to 72 UTF-8 bytes. This also applies to administrator resets and accounts created through the CLI. Existing credentials stay valid.

## Sessions

Session cookies use `HttpOnly` and `SameSite=Lax`.

The browser holds a random session token and SQLite stores its SHA-256 digest. Older sessions are migrated to the hashed format the next time they are used.

Saving account policies applies the chosen idle timeout to current sessions. UI interactions and active playback count as activity. Automatic polling and paused playback let the idle timer continue. API clients can explicitly record activity via `POST /api/auth/activity`. **No idle timeout** still honors the absolute expiration in `SESSION_ABSOLUTE_MAX_DAYS`, which defaults to 30 days.

Use **Sessions** to revoke individual sessions or all sessions for an account. Playback checks honor those revocations. Changing a password revokes the user's other sessions.

## Home HTTP access

```text
TV / phone / PC
      │
      └── local network ──> http://192.168.x.x:8000
```

`SECURE_COOKIES` defaults to `false` so session cookies work over local HTTP. Use this mode on a trusted home network because HTTP leaves traffic unencrypted. Keep direct HTTP port forwarding to port 8000 disabled.

## Internet access

Place SimpliTV behind HTTPS for remote access.

```text
Internet
   ↓
HTTPS / reverse proxy or tunnel
   ↓
SimpliTV
```

```env
SECURE_COOKIES=true
ENABLE_HSTS=true
```

Enable HSTS only when all users connect over HTTPS. Cloudflare Tunnel or Access, Caddy, Nginx, Traefik and other reverse proxies are optional infrastructure choices.

## Trusted proxies

SimpliTV accepts client IP forwarding headers only from configured proxies. This keeps clients from forging their own address for checks such as sign-in rate limiting. Set `TRUSTED_PROXIES` to the IP addresses or CIDR ranges of proxies you control.

```env
TRUSTED_PROXIES=127.0.0.1,::1
```

Use a comma-separated list. Exclude client networks and broad ranges such as `0.0.0.0/0`.

Public deployments can also restrict accepted `Host` values.

```env
ALLOWED_HOSTS=tv.example.com
```

Leave this empty for LAN setups where local IPs, `localhost` and mDNS names can vary.

## Authorization

The server checks the applicable permissions for each private route.

- Valid session and active account
- Completed mandatory password change
- Administrator role
- Access group membership
- Channel access
- Personal blocks
- Sensitive content preference
- Current existence of the channel and media

Direct requests to `/api/stream/{id}` pass through the same authorization checks. Long streams revalidate access periodically and end when the session or permission becomes invalid.

## Administrative actions

All of `/api/admin` requires the `admin` role, including Git-based system updates and publishing the global language. The public language endpoints expose locale names and UI translations only. Language packs come from a local configuration directory. Keep write access to that directory limited to trusted operators. Packs contain data and render as plain text.

## Browser protections

- Same-origin checks for browser state-changing requests and rejection of cross-site requests
- Restrictive Content Security Policy and referrer policy
- `X-Frame-Options: DENY` and `frame-ancestors 'none'`
- `X-Content-Type-Options: nosniff`
- Permissions Policy for unused browser APIs
- No permissive CORS
- OpenAPI documentation disabled by default

The cross-site checks apply to browser requests. Intentional administration from tools such as `curl` still requires a valid session and server-side permissions.

## Files and library

Only the designated public assets should be served as static files. Keep the repository, `.env`, `.git`, SQLite and internal files outside public web roots.

Streaming resolves the requested path against the configured media root. FFmpeg and FFprobe receive filenames as process arguments. YAML is parsed using safe loading functions.

Restrict the OS permissions of `.env`, the SQLite database and private keys to the appropriate accounts.

## Sign-in rate limits

SimpliTV temporarily limits failed attempts by account and source, with a higher threshold that applies across accounts from a given source. The counters live in memory and reset on restart. A public deployment can use a reverse proxy or edge provider for additional abuse controls.

## Development API docs

`/docs`, `/redoc` and `/openapi.json` are disabled by default. Enable them when needed for local development.

```env
ENABLE_API_DOCS=true
```

## Copyrighted content

Access controls help protect a private library. An authorized viewer receives the video data and can technically capture it. SimpliTV provides no DRM and grants no distribution rights. Content licensing and rights depend on how and where the software is used.

## Public deployment checklist

1. Complete administrator setup before publishing the installation.
2. Use HTTPS and set `SECURE_COOKIES=true`.
3. Enable HSTS only when all user connections use HTTPS.
4. Keep direct HTTP port forwarding to port 8000 disabled.
5. Keep Linux, Python and the dependencies up to date.
6. Restrict `TRUSTED_PROXIES` to infrastructure you control.
7. Back up SQLite and the portable configuration in the media library.
8. Review logs after deployment or authentication changes.

## Report a vulnerability

Keep credentials, tokens, databases and exploitable details of a real installation private. Use the repository's private reporting channel, such as Security Advisories, when available.

## Dependencies

Minimum security dependency versions are maintained in `requirements.txt`. Run `pip install --upgrade -r requirements.txt` when updating so packages do not stay at older versions that satisfied previous requirements.
