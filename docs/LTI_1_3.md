# TalktoFile LTI 1.3 setup

TalktoFile supports an optional LTI 1.3 resource-link launch path. It is disabled when `LTI_PLATFORM_CONFIG` is empty, so standalone sign-in, guest access, upload, chat, comparison, and output features keep using their existing flows.

The integration supports LTI Core launch and single sign-on. It does not implement LTI Advantage services such as grade passback, Deep Linking, or roster synchronization.

## Tool URLs

Configure these values in each LMS tool registration:

- OIDC login initiation URL: `https://talktofile.ai/api/lti/login`
- Launch/redirect URL: `https://talktofile.ai/api/lti/launch`
- Resource link target URL: `https://talktofile.ai/api/lti/launch`
- Tool configuration metadata: `https://talktofile.ai/api/lti/config`

Use your actual public backend URL if the backend is hosted on a separate domain. Set `LTI_REDIRECT_URI` to the exact launch/redirect URL registered at the LMS and `LTI_FRONTEND_URL` to the frontend origin. The browser must use HTTPS because the OIDC transaction cookie is Secure and SameSite=None.

## Register each LMS platform

LTI 1.3 is not a shared password or a one-click universal connection. Each LMS installation issues its own issuer, client ID, deployment ID, authorization endpoint, and signing key URL. An administrator registers TalktoFile as an external tool in the LMS and then provides those values to the TalktoFile operator. Register each deployment explicitly; do not trust arbitrary issuers.

Set `LTI_PLATFORM_CONFIG` to a JSON array. Example placeholders:

```json
[
  {
    "issuer": "https://lms.example.edu",
    "client_id": "YOUR_LMS_CLIENT_ID",
    "authorization_url": "https://lms.example.edu/mod/lti/auth.php",
    "jwks_url": "https://lms.example.edu/mod/lti/certs.php",
    "deployment_ids": ["YOUR_LMS_DEPLOYMENT_ID"],
    "target_link_uris": ["https://talktofile.ai/api/lti/launch"]
  }
]
```

Use the exact issuer, authorization endpoint, JWKS URL, client ID, and deployment ID shown by the LMS. Endpoint paths vary between Moodle, Canvas, Blackboard, Brightspace, and other platforms; do not copy the example Moodle paths into another LMS. Multiple platform objects can be added to the array. Restart the backend after changing environment variables.

## Moodle administrator steps

If no Moodle site is available, create a private test site using the official
[MoodleCloud free trial](https://www.moodlecloud.com/free-trial/). It currently
offers 28 days without a credit card and supports LTI 1.3. The account owner must
choose their password and accept MoodleCloud's terms. Use synthetic lesson and
learner data for the demo. This is a temporary test site; continuing after the
trial requires a separate hosting decision.

1. As Moodle administrator, open **Site administration → Plugins → Activity
   modules → External tool → Manage tools → Configure a tool manually**. Labels
   may differ by Moodle version. Do not paste the login URL into an automatic
   LTI Advantage registration field; TalktoFile currently uses manual registration.
2. Set these fields:

   | Moodle field | Value |
   |---|---|
   | Tool name | TalktoFile |
   | Tool URL | `https://talktofile.ai/api/lti/launch` |
   | LTI version | LTI 1.3 |
   | Initiate login URL | `https://talktofile.ai/api/lti/login` |
   | Redirection URI(s) | `https://talktofile.ai/api/lti/launch` |
   | Default launch container | New window |
   | Supports Deep Linking | Off |
   | Grade services / roster services | Do not enable |
   | Share launcher's name / email | Not required for the demo |

   Moodle's tool-public-key fields are for authenticating messages/services sent
   **from the tool to Moodle**. This Core-only tool sends none. Do not put Moodle's
   signing-key URL or TalktoFile's `/config` URL in those fields. Leave them unused
   if the Moodle version permits; if it requires a tool key, stop and provision a
   dedicated tool signing key before continuing. That screen still needs checking
   against the actual test-site version.
3. Save and open **View configuration details** on the tool card. Copy the exact
   platform issuer, client ID, deployment ID, authentication request URL and
   public keyset URL. The public keyset here belongs to **Moodle** and is used by
   TalktoFile to verify Moodle's signed launch.
4. Add those values to `LTI_PLATFORM_CONFIG` on the TalktoFile backend. Deployment
   IDs must be explicitly listed; an empty list disables that registration.
5. In a private test course, add an **External tool** activity using the saved
   TalktoFile registration. Launch as a teacher and as an enrolled test learner.
   Use a new window for the first interoperability check: browsers can block
   third-party cookies in embedded tools. Never disable browser protections to
   make an iframe launch work.

LTI login initiation supports GET and Moodle's form-encoded POST. `client_id`
may be omitted only when exactly one registration matches the issuer.

Other LMSs follow their own registration screens but use the same LTI 1.3 standard fields.

## Security and privacy behavior

- The backend accepts launches only from registered issuer/client pairs and configured deployments.
- Launch tokens are checked against the registered LMS JWKS, audience, authorized party, issuer, expiry/issued-at timestamps, nonce, resource-link ID, roles, message type and LTI version. Target and any supplied deployment hint must match the initiating login.
- The OIDC state and nonce expire after ten minutes, are single-use, and are bound to a Secure, HttpOnly, SameSite=None cookie. Pending transactions are bounded in memory. Restarting the backend requires pending users to relaunch. Multiple workers/replicas require a shared atomic TTL store before deployment; production currently uses one worker for document sessions too.
- The LMS subject and deployment are mapped to an internal TalktoFile account identifier. A short-lived app JWT is handed to the frontend in a URL fragment and removed from the address bar before analytics initialization. It stays in that tab's session storage; an existing standalone login is preserved. Leaving/expiring the LTI session restores the normal authentication provider.
- Existing document processing and session cleanup behavior remains in place. This integration does not add document persistence.
- The initial LTI app token expires after eight hours. When the user remains active, the app’s existing auth refresh endpoint renews the session using the existing token lifetime policy.
- LTI accounts use the existing Pro feature plan behavior. Apply any institutional usage limits separately before offering this broadly.

## Deployment checklist

1. Back up current backend and frontend deployment settings.
2. Deploy the code from the LTI branch through the normal review and release process.
3. Set `LTI_REDIRECT_URI`, `LTI_FRONTEND_URL`, and the platform JSON securely in the backend environment. Leave the platform JSON empty until a registration is ready.
4. Register the exact URLs at the LMS and verify an actual test launch.
5. Confirm existing standalone login and guest launch behavior remains available.

This implementation provides LTI 1.3 Core single sign-on. It is not represented as 1EdTech certified, and each LMS/platform version still needs an interoperability test before production rollout.

## Verification and demo

Run `python -m pytest backend/tests -q` from the repository root, and
`node --test tests/authStorage.test.mjs` (Node 24+) and `npm run build` from
`frontend/`. The signed-launch tests use a generated RSA key and an isolated
database; they do not prove Moodle browser interoperability. See
`MOODLE_DEMO.md` for the real-site acceptance check and recording outline.
