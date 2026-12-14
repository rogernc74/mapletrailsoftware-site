const assert = require('node:assert/strict');
const fs = require('node:fs');
const https = require('node:https');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { execFileSync } = require('node:child_process');
const { chromium } = require('playwright-core');

const { loadFirebaseModules, verifyFirebaseSession } = require('./firebase-session.cjs');

const source = path.resolve(__dirname, '../..');
const functionsOrigin = 'https://us-central1-acadie-staging.cloudfunctions.net';
const authOrigin = 'https://acadie-staging.firebaseapp.com';
const previewHost = 'acadie-preview.fixture.invalid';
const wrongHost = 'different-preview.fixture.invalid';
const previewPlan = JSON.parse(execFileSync('python3', [
  path.join(source, 'scripts/check_security_headers.py'), `https://${previewHost}`,
  '--firebase-auth-origin', authOrigin, '--firebase-functions-origin', functionsOrigin,
  '--render-preview-plan',
], { encoding: 'utf8', timeout: 8000 }));
const byRoute = {};
for (const { path, name, value } of previewPlan.headers) {
  byRoute[path] ??= {};
  assert(!(name in byRoute[path]));
  byRoute[path][name] = value;
}
const policies = Object.fromEntries(Object.entries(byRoute)
  .map(([route, headers]) => [route, headers['Content-Security-Policy-Report-Only']]));

const fixtureAppID = '1:472413034582:web:3d7c66c93bf08e89f843f7';
const fixtureSiteKey = 'R'.repeat(40);
const sdk = 'https://www.gstatic.com/firebasejs/13.4.0/';
// Firebase JS 13.4.0 uses this origin for the Enterprise exchange, distinct from the admin API.
const exchangeUrl = 'https://content-firebaseappcheck.googleapis.com/v1/projects/acadie-staging/apps/'
  + fixtureAppID + ':exchangeRecaptchaEnterpriseToken';
const checkoutOrigin = 'https://checkout.stripe.com';
const signInToken = 'synthetic-firebase-id';
const appCheckToken = 'synthetic-attestation';
const claimCode = 's'.repeat(43);
const mime = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript',
  '.mjs': 'text/javascript', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
  '.png': 'image/png', '.webp': 'image/webp', '.svg': 'image/svg+xml',
  '.woff2': 'font/woff2', '.woff': 'font/woff', '.ico': 'image/x-icon',
};
const sdkFiles = {
  'firebase-app.js': 'export function initializeApp(config) { window.fixtureFirebase = {project: config.projectId, auth: config.authDomain, appId: config.appId}; return { config }; }',
  'firebase-app-check.js': `
    export class ReCaptchaEnterpriseProvider { constructor(siteKey) { this.siteKey = siteKey; } }
    export function initializeAppCheck(app, options) { window.fixtureAppCheck = options.provider.siteKey === SITE; return { app, options }; }
    export async function getToken() {
      const response = await fetch(EXCHANGE, { method: 'POST', credentials: 'omit' });
      if (!response.ok) throw Error('Fixture attestation failed');
      return response.json();
    }
  `.replace(/EXCHANGE/, JSON.stringify(exchangeUrl)).replace(/SITE/, JSON.stringify(fixtureSiteKey)),
  'firebase-auth.js': `
    export function getAuth() { return { currentUser: null }; }
    export function onAuthStateChanged(auth, observer) {
      auth.notify = observer;
      queueMicrotask(() => observer(auth.currentUser));
    }
    export class OAuthProvider {
      constructor(id) { this.id = id; }
      setCustomParameters(parameters) { this.parameters = parameters; }
    }
    export class GoogleAuthProvider extends OAuthProvider { constructor() { super("google.com"); } }
    export async function signInWithPopup(auth, provider) {
      const user = { uid: "synthetic-user", email: "person@fixture.invalid",
        getIdToken: async () => TOKEN };
      window.fixtureAuth = { provider: provider.id, parameters: provider.parameters,
        language: auth.languageCode };
      auth.currentUser = user;
      auth.notify(user);
      return { user };
    }
    export async function signOut(auth) { auth.currentUser = null; auth.notify(null); }
  `.replace(/TOKEN/, JSON.stringify(signInToken)),
};

const sharedHeaders = {
  'Strict-Transport-Security': 'max-age=2592000',
  'X-Content-Type-Options': 'nosniff',
};

async function localSite(mode, directory, tls, { gifts = false } = {}) {
  const header = mode === 'report' ? 'Content-Security-Policy-Report-Only' : 'Content-Security-Policy';
  const generated = path.join(directory, `generated-${mode}-billing-config.js`);
  const server = https.createServer(tls, (request, response) => {
    const { pathname } = new URL(request.url, 'https://localhost');
    const headers = { ...sharedHeaders, ...byRoute[pathname] };
    if (mode === 'enforce' && policies[pathname]) {
      delete headers['Content-Security-Policy-Report-Only'];
      headers[header] = policies[pathname];
    }
    if (pathname === '/fixture-parent.html') {
      response.writeHead(200, { 'Content-Type': mime['.html'] });
      response.end('<title>Fixture frame host</title><iframe src="/"></iframe>');
      return;
    }
    const relative = pathname.endsWith('/') ? pathname + 'index.html' : pathname;
    const file = pathname === '/acadie/billing-config.js' ? generated : path.resolve(source, '.' + relative);
    if ((file !== generated && !file.startsWith(source + '/')) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
      response.writeHead(404, headers).end();
      return;
    }
    response.writeHead(200, { ...headers, 'Content-Type': mime[path.extname(file)] || 'application/octet-stream' });
    fs.createReadStream(file).pipe(response);
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const port = server.address().port;
  const origin = `https://${previewHost}:${port}`;
  try {
    execFileSync('python3', [path.join(source, 'scripts/configure-acadie-billing.py'), '--preview-origin', origin,
      ...(gifts ? ['--preview-gifts'] : []), '--output', generated], {
      env: {PATH: process.env.PATH, PYTHONDONTWRITEBYTECODE: '1', ACADIE_BILLING_PREVIEW_APP_CHECK_SITE_KEY: fixtureSiteKey,
        ACADIE_BILLING_PREVIEW_FIREBASE_JSON: JSON.stringify({apiKey: 'AIza' + 'F'.repeat(35), projectId: 'acadie-staging',
          authDomain: new URL(authOrigin).hostname, appId: fixtureAppID, messagingSenderId: '472413034582'})}, timeout: 8000,
    });
    return { origin, wrongOrigin: `https://${wrongHost}:${port}`, server };
  } catch (error) {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    throw error;
  }
}

function mockAction(pathname, body) {
  const billing = {
    '/getAcadieWebBilling': { active: false, canPurchase: true, canManage: false, canCancel: false,
      currency: 'CAD', plans: [{ id: 'monthly', amountMinor: 499 }, { id: 'annual', amountMinor: 3999 }] },
    '/createAcadieWebCheckout': { url: checkoutOrigin + '/fixture/plus' },
  };
  const gifts = {
    price: { currency: 'CAD', amountMinor: 2499 },
    status: { status: 'none' },
    claim: { status: 'queued' },
    checkout: { url: checkoutOrigin + '/fixture/gift' },
  };
  if (pathname === '/acadieGiftWebsite') return gifts[body.action];
  return billing[pathname];
}

async function browserCase(browser, origin, route, mode, expectedProvider = null, { checkoutPaused = false, plusOnly = false } = {}) {
  const gift = route.endsWith('/gift/');
  const payment = route.includes('/plus/');
  const french = route.includes('/fr-CA/');
  const context = await browser.newContext({ ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  let exchanges = 0;
  const assets = new Set(), missing = [], errors = [], unexpected = [], sdkLoads = new Set(), calls = [], checkout = [], violations = [];
  try {
    await context.route('**/*', async handler => {
      const req = handler.request();
      const url = new URL(req.url());
      if (url.origin === origin) return handler.continue();
      if (req.url().startsWith(sdk) && Object.hasOwn(sdkFiles, path.basename(url.pathname))) {
        const name = path.basename(url.pathname);
        sdkLoads.add(name);
        return handler.fulfill({ contentType: mime['.js'], headers: { 'Access-Control-Allow-Origin': origin },
          body: sdkFiles[name] });
      }
      if (req.url() === exchangeUrl && req.method() === 'POST') {
        exchanges++;
        return handler.fulfill({ headers: { 'Access-Control-Allow-Origin': origin }, json: { token: appCheckToken } });
      }
      if (url.origin === functionsOrigin) {
        const cors = {
          'Access-Control-Allow-Origin': origin,
          'Access-Control-Allow-Methods': 'POST, OPTIONS',
          'Access-Control-Allow-Headers': 'authorization, content-type, x-firebase-appcheck',
        };
        if (req.method() === 'OPTIONS') return handler.fulfill({ status: 204, headers: cors });
        const body = req.postDataJSON();
        const headers = req.headers();
        const label = url.pathname === '/acadieGiftWebsite' ? body.action : url.pathname.slice(1);
        const isSignedIn = url.pathname !== '/acadieGiftWebsite' || ['claim', 'status'].includes(body.action);
        calls.push({ label, body, method: req.method(), origin: headers.origin,
          hasAttestation: headers['x-firebase-appcheck'] === appCheckToken,
          hasExpectedAuthorization: isSignedIn ? headers.authorization === 'Bearer ' + signInToken
            : headers.authorization === undefined,
          hasReferrer: Boolean(headers.referer) });
        const json = mockAction(url.pathname, body);
        if (checkoutPaused && url.pathname === '/acadieGiftWebsite' && body.action === 'price') json.checkoutAvailable = false;
        if (!json) {
          unexpected.push(url.origin + url.pathname);
          return handler.fulfill({ status: 404, headers: cors });
        }
        return handler.fulfill({ headers: cors, json });
      }
      if (url.origin === checkoutOrigin && ['/fixture/plus', '/fixture/gift'].includes(url.pathname)) {
        checkout.push({ path: url.pathname, navigation: req.isNavigationRequest(),
          hasReferrer: Boolean(req.headers().referer) });
        return handler.fulfill({ contentType: mime['.html'], body: '<title>Synthetic checkout destination</title>' });
      }
      unexpected.push(url.origin + url.pathname);
      return handler.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    page.on('response', response => {
      const url = new URL(response.url());
      if (url.origin !== origin) return;
      if (response.ok()) assets.add(url.pathname);
      else missing.push([response.status(), url.pathname]);
    });
    page.setDefaultTimeout(6000);
    await page.exposeBinding('recordFixtureViolation', (_, entry) => violations.push(entry));
    await page.addInitScript(() => {
      window.addEventListener('securitypolicyviolation', event => {
        window.recordFixtureViolation([event.effectiveDirective, event.disposition, event.blockedURI]);
      });
    });
    const response = await page.goto(origin + route, { waitUntil: 'networkidle' });
    assert.equal(response.status(), 200);
    const header = mode === 'report' ? 'content-security-policy-report-only' : 'content-security-policy';
    assert.equal(response.headers()[header], policies[route]);
    assert.equal(await page.locator('html').getAttribute('lang'), french ? 'fr-CA' : 'en');
    assert.ok(await page.locator('main').isVisible());
    const styles = await page.locator('link[rel=stylesheet]').evaluateAll(links => links.map(link => link.href));
    assert.ok(styles.length, 'expected a stylesheet on this route');
    for (const href of styles) {
      const link = new URL(href);
      assert.equal(link.origin, origin);
      assert.ok(assets.has(link.pathname), link.pathname);
    }
    if (await page.locator('img').count()) {
      assert.ok(await page.locator('img').evaluateAll(images =>
        images.some(img => img.complete && img.naturalWidth > 0)), 'expected at least one image to load');
    }

    if (plusOnly && gift) {
      await page.locator('[data-gift-purchase-status]').filter({hasText: french ? 'indisponible' : 'unavailable'}).waitFor();
      for (const selector of ['[data-gift-buy]', '[data-gift-sign-in]', '[data-gift-claim]']) {
        assert.equal(await page.locator(selector).count(), 1);
        assert.equal(await page.locator(selector).isHidden(), true);
      }
      assert.equal(sdkLoads.size, 0);
      assert.equal(exchanges, 0);
      assert.deepEqual(calls, []);
      assert.deepEqual(checkout, []);
      assert.deepEqual(violations, []);
      assert.deepEqual(missing, []);
      assert.deepEqual(errors, []);
      assert.deepEqual(unexpected, []);
      return {mode, route, giftsDisabled: true};
    }
    if (checkoutPaused) {
      await page.locator('[data-gift-purchase-status]').filter({hasText: french ? 'suspendus' : 'paused'}).waitFor();
      assert.equal(await page.locator('[data-gift-buy]').isHidden(), true);
      assert.equal(exchanges, 1);
      assert.deepEqual(calls.map(call => call.label), ['price']);
      assert.deepEqual(violations, []);
      assert.deepEqual(errors, []);
      assert.deepEqual(unexpected, []);
      return {mode, route, explicitFalseCheckoutHidden: true};
    }
    if (payment) {
      if (gift) {
        await page.locator('[data-gift-price]').filter({ hasText: 'CAD' }).waitFor();
        await Promise.all([
          page.waitForResponse(response => response.url() === functionsOrigin + '/acadieGiftWebsite'
            && response.request().method() === 'POST' && response.request().postDataJSON().action === 'status'),
          page.locator('[data-gift-sign-in] [data-provider="' + expectedProvider + '"]').click(),
        ]);
        await page.locator('[data-gift-claim] [name="code"]').fill(claimCode);
        await page.locator('[data-gift-claim] button[type="submit"]').click();
        await page.waitForFunction(() => document.querySelector('[data-gift-claim] [name="code"]').value === '');
        assert.ok(await page.locator('[data-gift-claim-status]').textContent());
      } else {
        const giftLink = page.locator('[data-gifts-link]');
        assert.equal(await giftLink.count(), 1);
        await giftLink.waitFor({ state: plusOnly ? 'hidden' : 'visible' });
        await page.locator('[data-sign-in="' + expectedProvider + '"]').click();
        await page.locator('[data-plans]').waitFor();
        assert.ok((await page.locator('[data-price="monthly"]').textContent()).includes('CAD'));
        assert.ok(assets.has('/acadie/billing-state.mjs'), 'same-origin .mjs should load as JavaScript');
      }
      const expectedIdentity = { provider: expectedProvider + '.com', language: french ? 'fr' : 'en',
        parameters: expectedProvider === 'apple' ? { locale: french ? 'fr_CA' : 'en_CA' }
          : { prompt: 'select_account' } };
      assert.deepEqual(await page.evaluate(() => window.fixtureAuth), expectedIdentity);
      assert.deepEqual(await page.evaluate(() => window.fixtureFirebase),
        {project: 'acadie-staging', auth: new URL(authOrigin).hostname, appId: fixtureAppID});
      assert.equal(await page.evaluate(() => window.fixtureAppCheck), true);
    }
    assert.deepEqual(violations, [], 'unexpected CSP violation');
    assert.deepEqual(missing, [], 'same-origin asset request failed');
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, [], 'fixture attempted an unexpected destination');

    if (payment) {
      const target = gift ? '/fixture/gift' : '/fixture/plus';
      assert.deepEqual([...sdkLoads].sort(), Object.keys(sdkFiles).sort());
      await Promise.all([
        page.waitForURL(checkoutOrigin + target),
        page.locator(gift ? '[data-gift-buy]' : '[data-checkout="monthly"]').click(),
      ]);
      assert.equal(await page.title(), 'Synthetic checkout destination');
      assert.deepEqual(violations, [], 'unexpected CSP violation during checkout');
      assert.deepEqual(checkout, [{ path: target, navigation: true, hasReferrer: false }]);
      assert.deepEqual(calls.map(call => call.label), gift
        ? ['price', 'status', 'claim', 'checkout'] : ['getAcadieWebBilling', 'createAcadieWebCheckout']);
      for (const call of calls) {
        assert.equal(call.origin, origin);
        assert.equal(call.method, 'POST');
        assert.equal(call.hasReferrer, false);
        assert.equal(call.hasAttestation, true);
        assert.equal(call.hasExpectedAuthorization, true);
      }
      assert.equal(exchanges, calls.length);
      const last = calls.at(-1).body;
      assert.equal(last.locale, french ? 'fr-CA' : 'en');
      if (gift) {
        assert.equal(calls[2].body.code, claimCode);
        assert.match(last.orderID, /^[0-9a-f-]{36}$/);
      } else {
        assert.equal(last.returnPath, route);
        assert.equal(last.plan, 'monthly');
      }
    }
    return { mode, route, locale: french ? 'fr-CA' : 'en', sameOriginResponses: assets.size,
      auth: payment ? expectedProvider : null, syntheticCalls: calls.map(call => call.label),
      checkoutNavigation: checkout.length === 1, cspViolations: 0 };
  } finally {
    await context.close();
  }
}

async function framingCase(browser, origin, mode) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  try {
    await context.route('**/*', route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    const page = await context.newPage();
    const evidence = page.waitForEvent('console', { timeout: 6000, predicate: message =>
      /x-frame-options|frame-ancestors/i.test(message.text()) && /deny|none/i.test(message.text()),
    });
    await page.goto(origin + '/fixture-parent.html', { waitUntil: 'load' });
    const message = (await evidence).text();
    assert.ok(!page.frames().some(frame => frame.url() === origin + '/'));
    return { mode, frameBlocked: true,
      enforcingDirectiveObserved: mode === 'enforce' && /frame-ancestors/i.test(message) };
  } finally {
    await context.close();
  }
}

async function wrongOriginCase(browser, origin, route) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  const unexpected = [];
  try {
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin === origin) return route.continue();
      unexpected.push(url.origin);
      return route.abort();
    });
    const page = await context.newPage();
    const response = await page.goto(origin + route, { waitUntil: 'networkidle' });
    assert.equal(response.status(), 200);
    assert.deepEqual(await page.evaluate(async () => {
      const {billingConfig} = await import('/acadie/billing-config.js');
      const {giftConfig} = await import('/acadie/gift-config.js');
      return [billingConfig.enabled, giftConfig.enabled];
    }), [false, false]);
    assert.deepEqual(unexpected, []);
    return {route, disabledOnWrongOrigin: true, externalRequests: 0};
  } finally {
    await context.close();
  }
}

async function main() {
  const modules = loadFirebaseModules(process.argv.slice(2));
  const executablePath = process.env.CHROMIUM_EXECUTABLE;
  assert(executablePath, 'Set CHROMIUM_EXECUTABLE to the installed Chrome or Chromium executable');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'mapletrail-headers-'));
  let browser;
  try {
    const keyPath = path.join(directory, 'loopback.key');
    const certPath = path.join(directory, 'loopback.crt');
    execFileSync('openssl', [
      'req', '-x509', '-nodes', '-days', '1', '-newkey', 'rsa:2048',
      '-subj', `/CN=${previewHost}`, '-addext', `subjectAltName=DNS:${previewHost},DNS:${wrongHost}`,
      '-keyout', keyPath, '-out', certPath,
    ], { stdio: 'ignore', timeout: 15000 });
    const tls = { key: fs.readFileSync(keyPath), cert: fs.readFileSync(certPath) };
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: [
        '--disable-background-networking', '--no-first-run', '--disable-sync', '--no-proxy-server',
        `--host-resolver-rules=MAP ${previewHost} 127.0.0.1, MAP ${wrongHost} 127.0.0.1, MAP * ~NOTFOUND`,
      ],
    });
    const results = [];
    const framing = [];
    const originGuards = [];
    const pausedGifts = [];
    const plusOnly = [];
    const modes = ['report', 'enforce'];
    const routes = Object.keys(policies);
    const paymentRoutes = routes.filter(route => route.includes('/plus/'));
    assert.equal(paymentRoutes.length, 4);
    for (const mode of modes) {
      const { server, origin, wrongOrigin } = await localSite(mode, directory, tls, { gifts: true });
      try {
        for (const route of routes) {
          const providers = paymentRoutes.includes(route) ? ['google', 'apple'] : [null];
          for (const provider of providers) {
            try {
              results.push(await browserCase(browser, origin, route, mode, provider));
            } catch (error) {
              throw new Error(`Browser case failed for ${mode} ${route} ${provider ?? ''}`, { cause: error });
            }
          }
        }
        framing.push(await framingCase(browser, origin, mode));
        for (const route of ['/acadie/plus/gift/', '/acadie/fr-CA/plus/gift/']) {
          pausedGifts.push(await browserCase(browser, origin, route, mode, null, { checkoutPaused: true }));
        }
        for (const route of ['/acadie/plus/', '/acadie/fr-CA/plus/gift/']) {
          originGuards.push(await wrongOriginCase(browser, wrongOrigin, route));
        }
      } finally {
        server.closeAllConnections();
        await new Promise(resolve => server.close(resolve));
      }
      const preview = await localSite(mode, directory, tls);
      try {
        if (modules) {
          for (const route of ['/acadie/plus/', '/acadie/fr-CA/plus/']) {
            await verifyFirebaseSession(browser, preview.origin, route, mode, modules,
              { exchangeUrl, checkoutOrigin, functionsOrigin, mockAction });
          }
        }
        for (const route of paymentRoutes) {
          const providers = route.endsWith('/gift/') ? [null] : ['google', 'apple'];
          for (const provider of providers) {
            plusOnly.push(await browserCase(browser, preview.origin, route, mode, provider, { plusOnly: true }));
          }
        }
      } finally {
        preview.server.closeAllConnections();
        await new Promise(resolve => preview.server.close(resolve));
      }
    }
    assert.equal(results.length, (routes.length + paymentRoutes.length) * modes.length);
    const checkouts = results.filter(result => result.checkoutNavigation);
    assert.equal(checkouts.length, 2 * paymentRoutes.length * modes.length);
    assert.equal(plusOnly.filter(result => result.giftsDisabled).length, 2 * modes.length);
    const plusCheckouts = plusOnly.filter(result => result.checkoutNavigation);
    assert.equal(plusCheckouts.length, 4 * modes.length);
    const cases = results.length + framing.length + originGuards.length + pausedGifts.length + plusOnly.length;
    console.log(`Chrome ${browser.version()} passed ${cases} cases across ${routes.length} routes, including ${checkouts.length + plusCheckouts.length} mock checkouts.`);
  } finally {
    try {
      await browser?.close();
    } finally {
      fs.rmSync(directory, { recursive: true, force: true });
    }
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
