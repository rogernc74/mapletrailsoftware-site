const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const cdn = 'https://www.gstatic.com/firebasejs/13.4.0/';
const fileBySha256 = {
  '26673f502611bc7b382edfee3230c70954dd5e4982779185c7b6b657b5f69737': 'firebase-app.js',
  'fcd320da2e9d8ddf94a9eb9e1c7f6b3588f035148e556a15af7103adba971967': 'firebase-app-check.js',
  '9be3b6574c0c46f4a0bfb8d85436c30c89871a8d5a9fbeb0e0137d90a74667e9': 'firebase-auth.js',
};

// No arguments keeps the original suite offline. Verify all bytes before launching Chrome.
function loadFirebaseModules(args) {
  if (!args.length) return null;
  const local = args.length === 2 && args[0] === '--firebase-sdk-dir' && args[1];
  assert(local || (args.length === 1 && args[0] === '--firebase-sdk'), 'Invalid SDK options');
  const modules = new Map();
  for (const [expected, name] of Object.entries(fileBySha256)) {
    const body = local ? fs.readFileSync(path.join(local, name)) : execFileSync('/usr/bin/curl', [
      '-q', '-fsS', '--max-time', '20', '--max-filesize', '500000', '--proto', '=https', cdn + name,
    ], { timeout: 25000 });
    assert.equal(createHash('sha256').update(body).digest('hex'), expected, 'Unexpected SDK bytes for ' + name);
    modules.set(cdn + name, body);
  }
  return modules;
}

function fixtureToken(sub, generation) {
  const time = Math.floor(Date.now() / 1000);
  const claims = { sub, user_id: sub, generation, iat: time, auth_time: time, exp: time + 3600,
    firebase: { sign_in_provider: 'custom' } };
  return 'eyJhbGciOiJub25lIn0.' + Buffer.from(JSON.stringify(claims)).toString('base64url') + '.';
}

// Real client modules, synthetic identity and provider responses. No interactive OAuth or payment.
async function verifyFirebaseSession(browser, origin, route, mode, modules, fixtures) {
  const { exchangeUrl, checkoutOrigin, functionsOrigin, mockAction } = fixtures;
  const context = await browser.newContext({ ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  const events = new Set();
  const calls = [];
  const credentials = [];
  const failures = [];
  const uid = 'qa-local-header-check';
  const initial = fixtureToken(uid, 1);
  const refreshed = fixtureToken(uid, 2);
  const appToken = fixtureToken('app', 1);
  const auth = 'https://identitytoolkit.googleapis.com/v1/accounts:';
  const cors = { 'Access-Control-Allow-Origin': origin, 'Access-Control-Allow-Methods': 'POST, OPTIONS, GET',
    'Access-Control-Allow-Credentials': 'true' };
  try {
    await context.route('**/*', async handler => {
      const request = handler.request();
      const url = new URL(request.url());
      if (url.origin === origin) return handler.continue();
      const endpoint = url.origin + decodeURIComponent(url.pathname);
      const head = await request.allHeaders();
      const headers = { ...cors, 'Access-Control-Allow-Headers': head['access-control-request-headers'] || 'content-type' };
      if (request.method() === 'OPTIONS') return handler.fulfill({ status: 204, headers });
      if (modules.has(request.url())) {
        events.add(request.url());
        return handler.fulfill({ contentType: 'text/javascript', headers, body: modules.get(request.url()) });
      }
      if (endpoint === 'https://www.google.com/recaptcha/enterprise.js') {
        return handler.fulfill({ contentType: 'text/javascript', body: `
          window.grecaptcha = { enterprise: {
            ready: fn => fn(), render: (_, options) => { options.callback(); return 1; },
            execute: async () => 'fixture-only'
          }};
        ` });
      }
      if (endpoint === checkoutOrigin + '/fixture/plus') {
        if (head.referer || head.authorization || head['x-firebase-appcheck'] || !request.isNavigationRequest()
            || request.method() !== 'GET' || url.search) failures.push('navigation');
        events.add('checkout');
        return handler.fulfill({ contentType: 'text/html', body: '<title>Fixture</title>' });
      }
      const reply = (name, json) => {
        events.add(name);
        if (request.method() !== 'POST') failures.push('method');
        return handler.fulfill({ json, headers });
      };
      if (endpoint === auth + 'signInWithCustomToken') {
        return reply('login', { idToken: initial, refreshToken: 'fixture', expiresIn: '3600', isNewUser: false });
      }
      if (endpoint === auth + 'lookup') {
        return reply('lookup', { users: [{ localId: uid, email: 'qa@example.invalid', emailVerified: true }] });
      }
      if (endpoint === 'https://securetoken.googleapis.com/v1/token') {
        return reply('refresh', { access_token: refreshed, id_token: refreshed, refresh_token: 'fixture',
          expires_in: '3600', user_id: uid });
      }
      if (endpoint === exchangeUrl) {
        if (request.postDataJSON().recaptcha_enterprise_token !== 'fixture-only') failures.push('exchange');
        return reply('exchange', { token: appToken, ttl: '3600s' });
      }
      if (url.origin === functionsOrigin && ['/getAcadieWebBilling', '/createAcadieWebCheckout'].includes(url.pathname)) {
        const expected = url.pathname === '/getAcadieWebBilling' ? initial : refreshed;
        if (head.authorization !== 'Bearer ' + expected || head['x-firebase-appcheck'] !== appToken
            || head.cookie || head.referer || url.search) failures.push('billing headers');
        calls.push(url.pathname);
        return reply(url.pathname, mockAction(url.pathname, request.postDataJSON()));
      }
      failures.push('unexpected request to ' + url.hostname);
      return handler.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(8500);
    // A clean context may have no cookies even if the request opts into credentials.
    await page.exposeFunction('recordBillingMode', value => credentials.push(value));
    await page.addInitScript(function observeBilling(target) {
      const fetch = window.fetch;
      window.fetch = async function (input, options) {
        const url = new URL(input instanceof Request ? input.url : input, location.href);
        if (url.origin === target && window === window.top) {
          const request = new Request(input instanceof Request ? input.clone() : input, options);
          await window.recordBillingMode(request.credentials);
        }
        return fetch.call(window, input, options);
      };
    }, functionsOrigin);
    await page.exposeFunction('reportDirective', name => failures.push(name));
    await page.addInitScript(() => document.addEventListener('securitypolicyviolation',
      e => window.reportDirective(e.effectiveDirective)));
    await page.goto(origin + route);
    await page.locator('[data-sign-in="google"]').waitFor({ state: 'visible' });
    await page.evaluate(async sdk => {
      const auth = await import(sdk + 'firebase-auth.js');
      await auth.signInWithCustomToken(auth.getAuth(), 'synthetic-local');
    }, cdn);
    const plan = page.locator('[data-checkout="monthly"]');
    await plan.waitFor({ state: 'visible' });
    await page.evaluate(async sdk => {
      const auth = await import(sdk + 'firebase-auth.js');
      await auth.getAuth().currentUser.getIdToken(true);
    }, cdn);
    await Promise.all([page.waitForURL(checkoutOrigin + '/fixture/plus'), plan.click()]);
    assert.equal(await page.title(), 'Fixture');
    if (credentials.length !== 2 || credentials.some(mode => mode !== 'omit')) failures.push('billing credentials');
    assert.deepEqual(calls, ['/getAcadieWebBilling', '/createAcadieWebCheckout']);
    for (const name of [...modules.keys(), 'login', 'lookup', 'exchange', 'refresh', 'checkout']) {
      assert(events.has(name));
    }
    assert.deepEqual(failures, []);
    console.log('Firebase SDK session passed', mode, route);
  } catch (error) {
    throw new Error(['Firebase session failed', mode, route, error.name, ...events, ...failures].join(' '));
  } finally {
    await context.close();
  }
}

module.exports = { loadFirebaseModules, verifyFirebaseSession };
