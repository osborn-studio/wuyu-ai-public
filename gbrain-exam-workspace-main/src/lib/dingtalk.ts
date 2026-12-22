interface DingTalkSdk {
  env?: { platform?: string };
  ready?: (callback: () => void) => void;
  error?: (callback: (error: unknown) => void) => void;
  runtime?: { permission?: { requestAuthCode?: (options: { corpId: string; onSuccess: (result: { code?: string }) => void; onFail: (error: unknown) => void }) => void } };
}
declare global { interface Window { dd?: DingTalkSdk } }
export function isDingTalkClient() {
  return /DingTalk/i.test(navigator.userAgent) || !!(window.dd?.env?.platform && window.dd.env.platform !== 'notInDingTalk');
}
let sdkPromise: Promise<DingTalkSdk> | null = null;
function loadSdk(): Promise<DingTalkSdk> {
  if (window.dd) return Promise.resolve(window.dd);
  if (sdkPromise) return sdkPromise;
  sdkPromise = new Promise<DingTalkSdk>((resolve, reject) => {
    const script = document.createElement('script');
    let settled = false;
    const timer = setTimeout(() => finish(new Error('钉钉连接超时，请检查网络后重试。')), 10000);
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true; clearTimeout(timer); script.onload = script.onerror = null;
      if (error) { script.remove(); sdkPromise = null; reject(error); }
      else resolve(window.dd!);
    };
    script.src = 'https://g.alicdn.com/dingding/dingtalk-jsapi/2.13.4/dingtalk.open.js';
    script.async = true;
    script.onload = () => finish(window.dd ? undefined : new Error('钉钉 SDK 初始化失败，请重试。'));
    script.onerror = () => finish(new Error('无法加载钉钉 SDK，请检查网络后重试。'));
    document.head.appendChild(script);
  });
  return sdkPromise;
}
export async function requestDingTalkCode(corpId: string): Promise<string> {
  if (!isDingTalkClient()) throw new Error('请在钉钉客户端内打开此页面，系统将自动验证企业身份。');
  const dd = await loadSdk();
  if (!dd.env?.platform || dd.env.platform === 'notInDingTalk') throw new Error('请在钉钉客户端内打开此页面。');
  const requestCode = dd.runtime?.permission?.requestAuthCode;
  if (!dd.ready || !dd.error || !requestCode) throw new Error('当前钉钉客户端不支持免登，请更新客户端后重试。');
  return new Promise((resolve, reject) => {
    let settled = false, requested = false;
    const timer = setTimeout(() => finish(new Error('钉钉授权超时，请重试。')), 15000);
    const finish = (error?: Error, code?: string) => {
      if (settled) return;
      settled = true; clearTimeout(timer);
      if (error) reject(error); else resolve(code!);
    };
    try {
      dd.error!(() => finish(new Error('钉钉初始化失败，请重新验证。')));
      dd.ready!(() => {
        if (settled || requested) return;
        requested = true;
        try {
          requestCode({ corpId, onSuccess: result => { const code = typeof result?.code === 'string' ? result.code.trim() : ''; finish(code ? undefined : new Error('钉钉未返回有效授权码，请重试。'), code); }, onFail: () => finish(new Error('钉钉授权失败，请确认企业和应用访问权限后重试。')) });
        } catch { finish(new Error('无法发起钉钉授权，请重试。')); }
      });
    } catch { finish(new Error('钉钉初始化失败，请重新验证。')); }
  });
}
