// ScreenTime 看板 UI 冒烟脚本（开发用，不进运行时依赖）
//
// 依赖：ego-browser（见 https://github.com/CitroLabs/ego-browser 或同机安装目录）
// 用法：
//   1) 先启动看板：python server.py --open   （默认 http://127.0.0.1:12138/）
//   2) 运行：
//      ego-browser nodejs -e "await import('file:///E:/XJLC/AI/Product/ScreenTime-public/scripts/ui_smoke.mjs')"
//
// 脚本只读页面、不点「保存 / 清除数据」，可在真实数据上看板直接跑。

const BASE = "http://127.0.0.1:12138/";

const task = await createTaskSpace("st-ui-smoke");
const page = task.page("p1");

const results = [];
function check(name, ok, extra) {
  results.push({ name, ok: !!ok, extra: ok ? undefined : extra });
  if (!ok) throw new Error("FAIL " + name + " " + JSON.stringify(extra));
}
async function watchErrors() {
  await page.evaluate(() => {
    window.__errs = [];
    window.addEventListener("error", (e) => window.__errs.push(String(e.message)));
    window.addEventListener("unhandledrejection", (e) => window.__errs.push("rejection:" + String(e.reason)));
  });
}

// 1. 打开首页
await page.goto(BASE);
await watchErrors();

const info = await page.evaluate(() => ({
  tabs: [...document.querySelectorAll("#tabs .tab")].map((t) => t.dataset.k),
  tablist: document.getElementById("tabs")?.getAttribute("role"),
  icons: [...document.querySelectorAll(".icon-btn")].map((b) => b.getAttribute("aria-label")),
  appRows: document.querySelectorAll("#apps .row").length,
  hasSkip: !!document.querySelector("a.skip")
}));
check("4 tabs", info.tabs.join(",") === "today,week,month,year", info.tabs);
check("tablist role", info.tablist === "tablist", info.tablist);
check("icon buttons labelled", info.icons.join(",") === "刷新,设置", info.icons);
check("has skip link", info.hasSkip, info.hasSkip);

// 2. 四个页签都能渲染
for (const k of ["today", "week", "month", "year"]) {
  await page.click('#tabs .tab[data-k="' + k + '"]');
  await page.waitForFunction((kk) => document.querySelector("#tabs .tab.on")?.dataset.k === kk, k);
  await page.waitForFunction(() => (document.getElementById("chart")?.innerHTML || "").length > 50);
  const sizes = await page.evaluate(() => ({
    chart: document.getElementById("chart").innerHTML.length,
    apps: document.getElementById("apps").innerHTML.length
  }));
  check("tab " + k + " renders", sizes.chart > 50 && sizes.apps > 0, sizes);
}

// 3. 今日：切到前一天再回今天
await page.click('#tabs .tab[data-k="today"]');
await page.waitForFunction(() => document.querySelector("#tabs .tab.on")?.dataset.k === "today");
const nav = await page.evaluate(() => [...document.querySelectorAll("#dayNav a")].map((a) => a.textContent.trim()));
check("today has prev arrow", nav.includes("‹"), nav);
await page.click("#dayNav a");
await page.waitForFunction(() => /[?&]date=/.test(location.search));
await watchErrors();
check("prev day navigates", /date=\d{4}-\d{2}-\d{2}/.test(await page.url()), await page.url());
await page.click("#dayNav a.today");
await page.waitForFunction(() => location.search === "");

// 4. 键盘：focus 页签后按 ArrowRight 切到本周
await page.focus('#tabs .tab[data-k="today"]');
await page.keyboard.press("ArrowRight");
await page.waitForFunction(() => document.querySelector("#tabs .tab.on")?.dataset.k === "week");
check("keyboard arrow switches tab", true);

// 5. 本月：热力格可点 → 跳到某天
await page.click('#tabs .tab[data-k="month"]');
await page.waitForFunction(() => document.querySelector("#tabs .tab.on")?.dataset.k === "month");
const heatCount = await page.evaluate(() => document.querySelectorAll("#chart .heat .d").length);
check("month has heat cells", heatCount >= 28, heatCount);
await page.click('#chart .heat .d >> nth=0');
await page.waitForFunction(() => /[?&]date=/.test(location.search));
await watchErrors();
check("heat click -> date", /date=/.test(await page.url()), await page.url());

// 6. 设置弹层：语义、四页白名单、Esc 关闭并还焦点
await page.goto(BASE);
await watchErrors();
await page.click("#gear");
await page.waitForSelector("#mask.on");
const dlg = await page.evaluate(() => ({
  role: document.getElementById("mask").getAttribute("role"),
  modal: document.getElementById("mask").getAttribute("aria-modal"),
  selectsLabelled: [...document.querySelectorAll("#mask select")].every((s) => !!s.getAttribute("aria-label")),
  openWl: document.getElementById("openWl")?.tagName
}));
check("settings dialog semantics", dlg.role === "dialog" && dlg.modal === "true" && dlg.selectsLabelled && dlg.openWl === "BUTTON", dlg);

const langInfo = await page.evaluate(() => ({
  langs: (window.__LANGS__ || []).map((x) => x.code),
  hasSel: !!document.getElementById("setLang"),
  opts: [...document.querySelectorAll("#setLang option")].map((o) => o.value)
}));
check("language selector", langInfo.hasSel && langInfo.langs.includes("en") && langInfo.opts.includes("en"), langInfo);

// 切到英文再切回中文（不保存，不会写配置）
await page.evaluate(() => {
  const s = document.getElementById("setLang");
  s.value = "en";
  s.dispatchEvent(new Event("change"));
});
await page.waitForFunction(() => /Interface/.test(document.querySelector("#settingsBody")?.innerText || ""));
const enTexts = await page.evaluate(() => ({
  sec: document.querySelector("#settingsBody h4")?.textContent,
  htmlLang: document.documentElement.lang
}));
check("switch to English", enTexts.sec === "Interface" && enTexts.htmlLang === "en", enTexts);
await page.evaluate(() => {
  const s = document.getElementById("setLang");
  s.value = "zh";
  s.dispatchEvent(new Event("change"));
});
await page.waitForFunction(() => /界面/.test(document.querySelector("#settingsBody")?.innerText || ""));

await page.click("#openWl");
await page.waitForSelector(".wltab");
const wlTabs = await page.evaluate(() => [...document.querySelectorAll(".wltab")].map((t) => t.dataset.t));
check("whitelist 4 tabs", wlTabs.join(",") === "added,preset,all,unmatched", wlTabs);

const wlSave = await page.evaluate(() => ({
  save: !!document.getElementById("wlSave"),
  cancel: !!document.getElementById("wlCancel")
}));
check("whitelist save/cancel present", wlSave.save && wlSave.cancel, wlSave);

await page.click('.wltab[data-t="unmatched"]');
await page.waitForFunction(() => /未统计/.test(document.querySelector("#settingsBody")?.innerText || "") ||
  document.querySelector("#settingsBody")?.innerText.includes("漏记") ||
  document.querySelector("#settingsBody")?.innerText.includes("没有") ||
  document.querySelector("#settingsBody")?.innerText.includes("加载"));
check("unmatched tab renders", true);

await page.keyboard.press("Escape");
await page.waitForFunction(() => !document.getElementById("mask").classList.contains("on"));
const focused = await page.evaluate(() => document.activeElement?.id);
check("Esc closes settings & restores focus", focused === "gear", focused);

// 7. 页面错误
const errs = await page.evaluate(() => window.__errs || []);
check("no page errors", errs.length === 0, errs);

console.log(JSON.stringify({ ok: true, base: BASE, checks: results.length, results }, null, 1));
await task.finish({ keep: [] });
