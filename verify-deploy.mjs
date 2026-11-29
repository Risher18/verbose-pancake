// 先手公网版验收：给一个部署地址，验四件事。
//
//   node verify-deploy.mjs https://xianzuo.onrender.com
//
// 1. 首页能打开且是产品页面
// 2. /m 手机页能打开
// 3. /api/ping 里模型已配置（model: true）
// 4. 真调一次助手接口（走模型），确认 AI 在后端可用
const base = (process.argv[2] || '').replace(/\/$/, '');
if (!base) {
  console.error('用法: node verify-deploy.mjs https://xianzuo.onrender.com');
  process.exit(2);
}

let failed = 0;
const report = (name, ok, detail) => {
  console.log((ok ? 'PASS  ' : 'FAIL  ') + name + (detail ? '  — ' + detail : ''));
  if (!ok) failed += 1;
};

const get = async (path, timeout = 120000) => {
  try {
    const r = await fetch(base + path, { signal: AbortSignal.timeout(timeout) });
    return { status: r.status, text: await r.text() };
  } catch (error) {
    return { status: 0, text: String(error.cause?.code || error.message) };
  }
};

const home = await get('/');
report('首页可打开', home.status === 200 && /今天先做|先手/.test(home.text), 'HTTP ' + home.status + ' · ' + Math.round(home.text.length / 1024) + ' KB');

const mobile = await get('/m');
report('/m 手机页可打开', mobile.status === 200 && mobile.text.length > 100000, 'HTTP ' + mobile.status);

const ping = await get('/api/ping');
let model = null;
try { model = JSON.parse(ping.text); } catch { /* 非 JSON */ }
report('接口可达', ping.status === 200 && model?.ok === true, 'HTTP ' + ping.status);
report('模型已配置', model?.model === true, 'model_state=' + (model ? model.model_state : '未知'));

if (model?.model === true) {
  try {
    const r = await fetch(base + '/api/assistant', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: base },
      body: JSON.stringify({ text: '我今天最该做哪一件？为什么' }),
      signal: AbortSignal.timeout(120000)
    });
    const text = await r.text();
    let body = null;
    try { body = JSON.parse(text); } catch { /* 非 JSON */ }
    report('助手 AI 可调用', r.status === 200 && Boolean(body?.reply), 'HTTP ' + r.status + ' · ' + String(body?.reply || text).slice(0, 60));
  } catch (error) {
    report('助手 AI 可调用', false, String(error.cause?.code || error.message));
  }
}

console.log('\n' + (failed ? '有 ' + failed + ' 项失败' : '全部通过'));
process.exitCode = failed ? 1 : 0;
