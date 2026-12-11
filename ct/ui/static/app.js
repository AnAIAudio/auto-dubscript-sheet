const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const api = async (url, opts) => {
  const r = await fetch(url, { credentials: "same-origin", ...opts });
  if (r.status === 401) {
    location.replace("/login");
    throw new Error("다시 로그인해 주세요.");
  }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};
const pad = (ep) => String(ep).padStart(2, "0");
let timer = null;
let here = { page: "home", slug: null, ep: null };     // 왼쪽 메뉴에서 강조할 항목
let lastShow = null;                                    // 메뉴에 회차 목록을 표시할 작품

// ---------- 왼쪽 메뉴 ----------
const JOB_STATE = { running: ["처리 중", "run"], queued: ["대기", "wait"], done: ["완료", "ok"], failed: ["실패", "bad"], none: ["-", ""] };
async function services() {
  let s;
  try { s = await api("/api/status"); } catch (e) { $("#services").textContent = "서버 연결 안 됨"; return; }
  const names = { groq: "Groq", gemini: "Gemini", claude: "Claude", voices: "목소리" };
  $("#services").innerHTML = Object.entries(s.services).filter(([k]) => k !== "gemini").map(([k, v]) =>
    `<span title="${esc(v.detail)}"><span class="dot ${v.ok ? "ok" : "bad"}"></span>${names[k]}</span>`).join("");
  renderNav(s);
  $("#account-name").textContent = s.user.name;
  return s;
}

function renderNav(s) {
  const shows = s.shows || [];
  if (here.slug && shows.some((w) => w.slug === here.slug)) lastShow = here.slug;
  if (!lastShow || !shows.some((w) => w.slug === lastShow)) lastShow = shows[0]?.slug || null;
  const working = (s.agents || []).filter((a) => a.status === "drafting");
  const waiting = (s.agents || []).filter((a) => !a.approved && a.status !== "drafting");
  const eps = (s.jobs || []).filter((j) => j.show === lastShow).sort((a, b) => b.ep - a.ep);
  const showTitle = shows.find((w) => w.slug === lastShow)?.title || "";
  $("#nav").innerHTML = `
    <a class="agent-btn ${here.page === "agent" ? "on" : ""}" href="#/agent"><b>🤖 에이전트 ${working.length ? '<span class="pulse"></span>' : ""}</b>
      <small>${working.length ? `${esc(working[0].title)} 조사 중…` : "제목만 넣으면 작품을 조사해요"}</small></a>
    ${working.concat(waiting).map((a) => `<a class="nav ${here.page === "show" && here.slug === a.slug ? "on" : ""}" href="#/show/${esc(a.slug)}">
      <span>${a.status === "drafting" ? '<span class="dot run"></span>' : '<span class="dot" style="background:#F59E0B"></span>'}${esc(a.title)}</span>
      <small>${a.status === "drafting" ? "조사 중" : a.status === "failed" ? "실패" : "승인 대기"}</small></a>`).join("")}
    <div class="sec">작품</div>
    ${shows.map((w) => `<a class="nav ${w.slug === here.slug ? "on" : ""}" href="#/show/${esc(w.slug)}">
      <span>${esc(w.title)}</span><small>${(s.jobs || []).filter((j) => j.show === w.slug).length}화</small></a>`).join("")}
    ${lastShow ? `<div class="sec">회차 · ${esc(showTitle)}</div>
    ${eps.map((j) => { const [label] = JOB_STATE[j.queued ? "queued" : j.status] || [j.status];
      return `<a class="nav ${here.page === "job" && here.slug === j.show && here.ep === j.ep ? "on" : ""}" href="#/job/${j.show}/${j.ep}">
        <span>EP${pad(j.ep)}</span><small>${label}</small></a>`; }).join("") || '<span class="mute" style="padding:4px 10px">아직 없어요</span>'}` : ""}
    <a class="add" href="#/">＋ 새 회차 넣기</a>
    <a class="nav design-link ${here.page === "design" ? "on" : ""}" href="#/design"><span>⚙ 설계 노트</span><small>기술·디테일</small></a>`;
}

// ---------- 홈 화면에서 새 회차 등록 ----------
let picked = [];
function kindOf(name) {
  const n = name.toLowerCase();
  if (/\.(mp4|mov|mkv|m4v)$/.test(n)) return "영상";
  if (n.endsWith(".xlsx")) return "시트 (영어 = 템플릿 · 번역 초벌 = 참고, 자동 구분)";
  if (n.endsWith(".srt")) return "자막 SRT (영어/번역 초벌 자동 구분)";
  if (/\.(docx|txt)$/.test(n)) return "한글 대본 (화자 힌트 · 한글 내용이 있으면 자동 인식)";
  return "알 수 없음 (영상·xlsx·srt·docx·txt만 써요)";
}
function guessEp(names) {
  for (const n of names) {
    const m = n.match(/(\d{1,2})\s*회/) || n.match(/EP\s*0*(\d{1,2})/i) || n.match(/^0*(\d{1,3})_/);
    if (m) return +m[1];
  }
  return "";
}

async function home() {
  here = { page: "home", slug: null, ep: null };
  const s = await services();
  const jobs = (s?.jobs || []).slice().sort((a, b) => (a.show === b.show ? b.ep - a.ep : a.title.localeCompare(b.title)));
  $("#app").innerHTML = `
    <div class="head"><h1>새 회차 넣기</h1></div>
    <p class="lead">영상과 시트를 넣으면 최종 시트와 확인 목록이 나와요. 승인된 작품만 고를 수 있어요. 새 작품은 왼쪽 <b>🤖 에이전트</b>에서 제목만 넣어 시작하세요.</p>
    <div class="card">
      <div class="drop" id="drop"><b>파일을 여기에 끌어다 놓으세요</b>
        <span class="mute">영상(필수) · 영어 템플릿 xlsx · 영어 SRT · 번역 초벌 · 한글 대본(docx/txt) — 한꺼번에 놓아도 돼요</span>
        <input type="file" id="pick" multiple hidden></div>
      <ul class="files" id="files"></ul>
      <div class="row">
        <label>작품 <select id="show">${(s?.shows || []).map((w) => `<option value="${esc(w.slug)}" ${w.slug === lastShow ? "selected" : ""}>${esc(w.title)}</option>`).join("")}</select></label>
        <label>회차 <input type="number" id="ep" min="1" max="99" style="width:80px"></label>
        ${optionBoxes({ no_tcritic: false, no_fit: false, no_emotion: false }, "new")}
        <button class="primary" id="go" disabled>시작</button>
        <span id="msg" class="mute"></span>
      </div>
    </div>
    <div class="card"><h2>모든 회차</h2>${jobs.length ? `<table><tr><th>작품</th><th>회차</th><th>상태</th><th>결과</th><th></th></tr>${jobs.map((j) => {
      const [label, cls] = JOB_STATE[j.queued ? "queued" : j.status] || [j.status, ""];
      return `<tr><td>${esc(j.title)}</td><td><b>EP${pad(j.ep)}</b></td><td><span class="chip ${cls}">${label}</span></td>
      <td class="mute">${j.outputs.map(esc).join("<br>")}</td><td><a class="btn" href="#/job/${j.show}/${j.ep}">열기</a></td></tr>`; }).join("")}</table>`
      : '<span class="mute">아직 없어요</span>'}</div>`;
  const drop = $("#drop"), pick = $("#pick");
  const show = () => {
    $("#files").innerHTML = picked.map((f) => `<li><span>${esc(f.name)}</span><span class="tag">${kindOf(f.name)}</span></li>`).join("")
      + (picked.some((f) => kindOf(f.name) === "영상") ? "" : '<li><span>영상</span><span class="tag need">필수</span></li>')
      + (picked.some((f) => f.name.toLowerCase().endsWith(".xlsx")) ? "" : '<li><span class="warn">템플릿이 없으면 번호·시간을 음성으로 만들어 검토용만 나와요</span><span class="tag">선택</span></li>');
    if (!$("#ep").value) $("#ep").value = guessEp(picked.map((f) => f.name));
    $("#go").disabled = !picked.some((f) => kindOf(f.name) === "영상");
  };
  drop.onclick = () => pick.click();
  pick.onchange = () => { picked = [...picked, ...pick.files]; show(); };
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); picked = [...picked, ...e.dataTransfer.files]; show(); };
  $("#go").onclick = async () => {
    const form = new FormData();
    picked.forEach((f) => form.append("files", f));
    form.append("ep", $("#ep").value);
    form.append("slug", $("#show").value);
    form.append("gemini", false);
    form.append("options", JSON.stringify(readOptions("new")));
    $("#go").disabled = true;
    $("#msg").textContent = "파일 올리는 중… (영상이 크면 몇십 초)";
    try {
      const r = await api("/api/jobs", { method: "POST", body: form });
      picked = [];
      location.hash = `#/job/${r.show}/${r.ep}`;
    } catch (e) { $("#msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; $("#go").disabled = false; }
  };
  show();
}

// ---------- 회차 화면 ----------
const GROUPS = [["준비", "받아쓰기·타임코드", ["inputs", "audio", "asr", "timing"]],
  ["화자", "자막·목소리", ["attach", "enroll", "speaker", "captions", "critic", "gemini"]],
  ["번역", "브리핑·비평·감정", ["briefing", "translate", "tcritic", "fit", "emotion"]],
  ["검사", "규칙·양식", ["rules", "export"]], ["확인 목록", "", ["review"]]];

// 회차별로 끌 수 있는 단계. 서버의 no_xxx는 꺼짐을 뜻하고, 화면 체크 상자는 켜짐을 표시한다.
const OPTION_LABEL = { no_tcritic: "번역 비평", no_fit: "길이 맞춤", no_emotion: "감정 태그" };
function optionBoxes(options, where) {
  return Object.entries(OPTION_LABEL).map(([k, label]) =>
    `<label class="opt"><input type="checkbox" data-opt="${where}" data-key="${k}" ${options && options[k] ? "" : "checked"}> ${label}</label>`).join("");
}
function readOptions(where) {
  const out = {};
  document.querySelectorAll(`input[data-opt="${where}"]`).forEach((box) => { out[box.dataset.key] = !box.checked; });
  return out;
}

function stepper(j) {
  const finished = new Set([...j.done, ...(j.skipped || [])]);
  return `<div class="stepper">${GROUPS.map(([name, sub, keys], i) => {
    const state = keys.every((k) => finished.has(k)) ? "done" : keys.includes(j.current) ? "now" : "";
    const detail = state === "now" ? `${(j.steps.find((s) => s.key === j.current) || {}).label || ""}${j.detail ? ` · ${j.detail}` : ""}` : sub;
    const last = i === GROUPS.length - 1;
    const total = j.review_counts ? Object.values(j.review_counts).reduce((a, b) => a + b, 0) : null;
    return `<div class="st ${state}"><div class="c">${state === "done" ? "✓" : i + 1}</div>
      <div class="t"><b>${name}</b><small>${esc(last && total != null ? `${total}줄` : detail)}</small></div>${last ? "" : '<div class="ln"></div>'}</div>`;
  }).join("")}</div>`;
}

async function job(slug, ep) {
  clearInterval(timer);
  here = { page: "job", slug, ep };
  services();
  const render = async () => {
    let j;
    try { j = await api(`/api/jobs/${slug}/${ep}`); } catch (e) { $("#app").innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    const [label, cls] = JOB_STATE[j.status] || [j.status, ""];
    const final = j.outputs.find((f) => f.includes("FINAL"));
    const shift = j.timing ? j.timing.sections.map((s) => s.offset_ms) : null;
    const rc = j.review_counts;
    const keepLearning = $("#learning_box") && $("#learning_box").innerHTML;
    $("#app").innerHTML = `
      <div class="head"><h1>${esc(j.title)} · EP${pad(ep)}</h1><span class="chip ${cls}">${label}</span><span class="sp"></span>
        <button id="rerun">다시 돌리기</button>
        ${final ? `<a class="btn primary" href="/api/jobs/${slug}/${ep}/files/${encodeURIComponent(final)}">최종 시트 받기</a>` : ""}</div>
      <div class="card"><h2>진행<span>${j.rules ? `규칙 오류 ${j.rules.errors} · 확인 ${j.rules.review}` : esc(j.status === "running" ? "처리 중 · 화면이 저절로 바뀌어요" : "")}</span></h2>
        ${stepper(j)}
        ${j.status === "running" ? `<div class="bar"><i style="width:${Math.round(j.done.length / j.steps.length * 100)}%"></i></div>` : ""}
        ${j.error ? `<p class="err">${esc(j.error)}</p>` : ""}
        <div class="row opts"><span class="mute">다음 실행에 쓸 단계</span>${optionBoxes(j.options, "job")}
          <span class="mute" id="opt_msg">끄면 '다시 돌리기'부터 적용</span></div>
        ${j.fit ? `<p class="mute">길이 맞춤: 긴 줄 ${j.fit.long} → 줄임 ${j.fit.kept} (뜻 검증 통과) · 검증 탈락 ${j.fit.rejected} · 못 줄임 ${j.fit.missed} · 시간 칸이 너무 짧아 사람 몫 ${j.fit.slot}</p>` : ""}</div>
      ${j.reviewable ? `<div class="grid"><div class="card"><h2>지금 할 일 · 검토<span>원음 듣고 화자·대사 확인</span></h2>
        <div class="pr"><div class="p one"><b>${rc[1]}</b><small>1순위 · 꼭 확인</small></div><div class="p two"><b>${rc[2]}</b><small>2순위</small></div><div class="p three"><b>${rc[3]}</b><small>3순위</small></div></div>
        <div class="row"><a class="btn primary" href="#/review/${slug}/${ep}/1">1순위 검토 시작</a><a class="btn" href="#/review/${slug}/${ep}/2">2순위까지</a>
          <a class="btn" href="#/review/${slug}/${ep}/3">전체</a><a class="btn" href="#/samples/${slug}/${ep}">견본 고르기</a></div>
        ${j.stats && j.stats.reviewed_speaker_rows ? `<p class="mute">검토 기록: 화자 확인 ${j.stats.reviewed_speaker_rows}행 중 툴 판정 유지 ${j.stats.tool_speaker_kept}행 (${Math.round((j.stats.tool_speaker_accuracy_on_reviewed || 0) * 100)}%)</p>` : ""}
        <div style="margin-top:14px">${foldBriefing(j)}
          <details class="fold" id="learning_fold"><summary>학습 점검<span id="learning_sum">검토 후 자동</span></summary><div class="in" id="learning_box">${keepLearning || ""}</div></details>
          ${foldLog(j, shift)}</div></div>
        <div>${codexCard(slug, ep, j.codex)}
        <div class="card"><h2>결과 파일</h2>${j.outputs.map((f) => `<div class="file"><i>XLSX</i><div class="n">${esc(f)}
          <div class="mute">${f.includes("템플릿없음") ? "검토용 · 원본 템플릿 없이 만든 시트" : f.includes("FINAL") ? "납품용 · 양식 그대로" : f.includes("확인목록") ? "사람 확인용" : ""}</div></div>
          <a class="btn" href="/api/jobs/${slug}/${ep}/files/${encodeURIComponent(f)}">받기</a></div>`).join("") || '<span class="mute">아직 없어요</span>'}</div></div></div>`
      : `<div class="card">${foldLog(j, shift, true)}</div>`}`;
    document.querySelectorAll('input[data-opt="job"]').forEach((box) => box.onchange = async () => {
      const r = await api(`/api/jobs/${slug}/${ep}/options`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(readOptions("job")) });
      $("#opt_msg").textContent = `저장됨 · 꺼짐: ${Object.keys(r).filter((k) => r[k]).map((k) => OPTION_LABEL[k]).join(", ") || "없음"}`;
    });
    $("#rerun").onclick = async () => { await api(`/api/jobs/${slug}/${ep}/rerun`, { method: "POST" }); render(); };
    codexWire(slug, ep, render);
    if (j.reviewable && !keepLearning) learningCard(slug, ep);
    if (!["running", "queued"].includes(j.status)) { clearInterval(timer); services(); }
  };
  await render();
  timer = setInterval(render, 3000);
}

function foldBriefing(j) {
  const b = j.briefing;
  if (!b) return "";
  return `<details class="fold"><summary>회차 브리핑<span>${b.found ? `출처 ${b.sources.length}개` : "찾은 정보 없음"}</span></summary><div class="in">
    ${b.found ? `<p style="margin-top:0">${esc(b.summary_ko)}</p>
      ${b.people.length ? `<p class="mute">다른 화자: ${b.people.map((x) => `${esc(x.who_ko)} → <b>${esc(x.code_hint)}</b>`).join(" · ")}</p>` : ""}
      <ul>${b.notes_es.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>
      <p class="mute">${b.sources.map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(u.slice(0, 70))}</a>`).join("<br>")}</p>`
    : '<p class="mute">이 회차 정보를 인터넷에서 찾지 못해서 작품 정보만으로 번역했어요.</p>'}</div></details>`;
}

function foldLog(j, shift, open = false) {
  return `<details class="fold" ${open ? "open" : ""}><summary>처리 기록<span>로그</span></summary><div class="in">
    ${shift ? `<p class="mute">타임코드: 5분 구간별 밀림 ${shift.join(", ")}ms ${j.timing.big_shift ? "→ 실제 말소리에 맞춰 보정함" : "→ 0.5초 미만이라 템플릿 시간 유지"}</p>` : ""}
    <p class="mute">입력: ${esc(Object.entries(j.files || {}).filter(([k, v]) => v && k !== "unknown").map(([k, v]) => v).join(" · "))}</p>
    <pre class="log">${esc(j.log.join("\n"))}</pre></div></details>`;
}

// ---------- Codex 최종 검수 ----------
function codexCard(slug, ep, cx) {
  const ex = cx && cx.export, im = cx && cx.import;
  return `<div class="card" id="codex"><h2>Codex 최종 검수<span>번역·외국어만</span></h2>
    <div class="mini"><div>① 패키지 만들기</div><div>② Codex가 검수</div><div>③ 결과 넣기</div></div>
    ${im ? `<p class="mute" style="margin:0">${cx.stale ? '<span class="warn">결과를 넣은 뒤 회차를 다시 돌려서 줄이 바뀌었어요. 패키지를 다시 만들어 검수받으세요.</span>'
      : `제안 <b>${im.accepted}</b>개 받음 · ${Object.entries(im.by_kind || {}).map(([k, v]) => `${esc(k)} ${v}`).join(" · ")} → 1순위 검토에 포함 (<kbd>C</kbd>로 받기)
        ${im.rejected.length ? ` · <span class="warn">못 쓴 제안 ${im.rejected.length}개</span>` : ""}`}</p>` : '<p class="mute" style="margin:0">다른 AI(Codex)가 번역을 한 번 더 봐요. 시트는 고치지 않고 "고칠 목록"만 돌려줘요.</p>'}
    <div class="row"><button id="codex_export">${ex ? "패키지 다시 만들기" : "패키지 만들기"}</button>
      <label class="btn" style="cursor:pointer">결과 파일 고르기<input type="file" id="codex_file" accept=".xlsx,.csv" hidden></label>
      <button id="codex_import">결과 넣기</button></div>
    <p class="mute" id="codex_msg">${ex ? `패키지: ${esc(ex.folder.split("/").slice(-2).join("/"))} · ${esc(ex.at)}` : ""}</p>
    ${im && im.rejected.length ? `<details><summary class="mute">못 쓴 제안 보기</summary><table>${im.rejected.map((r) => `<tr><td>${esc(String(r.n))}행</td><td class="mute">${esc(r.why)}</td></tr>`).join("")}</table></details>` : ""}
  </div>`;
}

function codexWire(slug, ep, render) {
  const ex = $("#codex_export"), im = $("#codex_import");
  if (!ex) return;
  $("#codex_file").onchange = () => { const f = $("#codex_file").files[0]; if (f) $("#codex_msg").textContent = `고른 파일: ${f.name}`; };
  ex.onclick = async () => {
    ex.disabled = true; $("#codex_msg").textContent = "만드는 중…";
    try {
      await api(`/api/jobs/${slug}/${ep}/codex/export`, { method: "POST" });
      const link = document.createElement("a");
      link.href = `/api/jobs/${encodeURIComponent(slug)}/${ep}/codex/archive`;
      link.textContent = "검수 파일 ZIP 다운로드";
      $("#codex_msg").replaceChildren(link);
    }
    catch (e) { $("#codex_msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
    ex.disabled = false;
  };
  im.onclick = async () => {
    const f = $("#codex_file").files[0];
    if (!f) { $("#codex_msg").innerHTML = '<span class="err">먼저 "결과 파일 고르기"로 검수결과.xlsx를 골라 주세요.</span>'; return; }
    const form = new FormData(); form.append("file", f);
    im.disabled = true; $("#codex_msg").textContent = "확인 중…";
    try { await api(`/api/jobs/${slug}/${ep}/codex/import`, { method: "POST", body: form }); render(); }
    catch (e) { $("#codex_msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; im.disabled = false; }
  };
}

// ---------- 학습 결과 확인 ----------
async function learningCard(slug, ep) {
  const box = $("#learning_box");
  if (!box) return;
  const { report: r, style, calibration: cal } = await api(`/api/jobs/${slug}/${ep}/learning`);
  if (!r) { box.innerHTML = '<p class="mute" style="margin:0">검토를 "최종 시트에 반영"하면 학습 점검 결과가 여기에 나와요.</p>'; return; }
  const pct = (x) => x == null ? "-" : Math.round(x * 100) + "%";
  const status = { saved: "✅ 학습함", not_saved: "⛔ 정확도가 떨어져서 학습 안 함", nothing_new: "새 견본 없음", skipped: "건너뜀" }[r.status] || r.status;
  if ($("#learning_sum")) $("#learning_sum").textContent = { saved: "학습함", not_saved: "학습 안 함", nothing_new: "새 견본 없음", skipped: "건너뜀" }[r.status] || r.status;
  box.innerHTML = `<div><span class="mute">${esc(r.at || "")}</span>
    <p>${status}${r.reason ? ` · ${esc(r.reason)}` : ""}</p>
    ${r.reviewed_cast_lines ? `<p class="mute">화자 확인 ${r.reviewed_cast_lines}줄 (시험지) · 견본 ${r.sample_lines ?? 0}줄 → 학습에 씀 ${r.accepted.length} · 제외 ${r.skipped.length}
      ${r.tool_confused ? ` · 그중 툴이 헷갈려하던 줄 ${r.tool_confused}개 (가장 많이 배우는 줄)` : ""}<br>
      이 회차 화자 정확도 (확인한 줄 기준): 학습 전 ${pct(r.accuracy_before)} → 학습 후 ${pct(r.accuracy_after)}
      ${r.other_episodes.map((o) => `<br>${esc(o.episode)}: ${pct(o.before)} → ${pct(o.after)} (${o.lines}줄)`).join("")}</p>` : ""}
    ${r.forced ? `<p class="warn">시험에서는 정확도가 떨어졌지만 '그래도 학습'으로 저장했어요.</p>` : ""}
    ${cal ? `<p class="mute">자동 확정 기준: 차이 ${cal.auto_margin} 이상 (확인한 ${cal.lines}줄로 다시 맞춤, ${esc(cal.updated)})</p>` : ""}
    ${r.skipped && r.skipped.length ? `<details><summary>견본에서 뺀 줄 ${r.skipped.length}개 (소리 문제)</summary>
      <table>${r.skipped.map((h) => `<tr><td>${h.n}행</td><td>${esc(h.code)}</td><td class="mute">${esc(h.reason)}</td></tr>`).join("")}</table></details>` : ""}
    ${r.status === "not_saved" ? `<p><button id="force">그래도 학습 (견본이 확실해요)</button></p>` : ""}
    ${style && style.suggestions && style.suggestions.length ? `<p><b>번역 규칙 제안</b> <span class="mute">고친 번역 ${style.edits}줄에서 찾은 패턴 · 적용하면 다음 회차부터 반영</span></p>
      <table>${style.suggestions.map((g) => `<tr><td>${esc(g.rule)}<div class="mute">${esc(g.why)} · 근거 ${g.examples.join(", ")}행</div></td>
        <td>${g.applied ? "적용됨" : `<button data-style="${esc(g.id)}">적용</button>`}</td></tr>`).join("")}</table>`
      : style && style.status === "few_edits" ? `<p class="mute">번역 수정 ${style.edits}줄 · 3줄 이상 고치면 규칙 제안을 만들어요</p>`
      : style && style.status === "error" ? `<p class="warn">번역 규칙 제안 실패: ${esc(style.error)}</p>` : ""}
  </div>`;
  const force = $("#force", box);
  if (force) force.onclick = async () => {
    force.disabled = true; force.textContent = "저장 중…";
    await api(`/api/jobs/${slug}/${ep}/learning/force`, { method: "POST" }); learningCard(slug, ep);
  };
  box.querySelectorAll("[data-style]").forEach((b) => b.onclick = async () => {
    b.disabled = true; await api(`/api/jobs/${slug}/${ep}/style/${encodeURIComponent(b.dataset.style)}`, { method: "POST" }); learningCard(slug, ep);
  });
}

// ---------- 검토 화면 ----------
async function review(slug, ep, priority, mode = "review") {
  clearInterval(timer);
  here = { page: "job", slug, ep };
  services();
  const picking = mode === "samples";
  const [{ items }, info] = await Promise.all([
    api(picking ? `/api/jobs/${slug}/${ep}/samples` : `/api/jobs/${slug}/${ep}/review?priority=${priority}`),
    api(`/api/jobs/${slug}/${ep}`)]);
  // 숫자 키는 이 작품의 출연자 순서(1번부터 최대 7명), 가이드, ‘이름 직접 입력’ 순으로 배정한다.
  const CAST = info.cast || {};
  const codes = Object.keys(CAST).slice(0, 7);
  const keyCode = Object.fromEntries(codes.map((c, k) => [String(k + 1), c]));
  const guideKey = String(codes.length + 1), typeKey = String(codes.length + 2);
  const castKeys = codes.map((c, k) => `<kbd>${k + 1}</kbd> ${esc(c)}`).join(" ");
  let i = Math.max(0, items.findIndex((x) => !x.done));
  const audio = new Audio();
  const speakerOf = (it) => it.new_speaker ?? it.speaker;
  const draw = () => {
    const left = items.filter((x) => !x.done).length;
    $("#app").innerHTML = `
      <div class="sticky"><div class="row" style="margin:0">
        <a class="btn" href="#/job/${slug}/${ep}">← EP${String(ep).padStart(2, "0")}</a>
        <b>${picking ? "견본 고르기" : "검토"} ${items.length - left}/${items.length}</b>
        <button class="primary" id="apply">최종 시트에 반영</button><span id="msg" class="mute"></span></div>
        ${picking ? `<div class="keys"><b>확실한 줄만 견본으로.</b> <kbd>Space</kbd> 다시 듣기 · <kbd>Enter</kbd> 확실함 (보이는 화자 그대로) ·
          ${castKeys} 확실함 (그 사람으로) · <kbd>X</kbd> 확실하지 않음 (건너뜀) · <kbd>↑</kbd><kbd>↓</kbd> 이동</div>`
        : `<div class="keys"><kbd>Space</kbd> 다시 듣기 · ${castKeys} <kbd>${guideKey}</kbd> ${esc(info.guide || "GUÍA")}
          <kbd>${typeKey}</kbd> 이름·역할명 입력 · <kbd>Enter</kbd> 맞음(그대로) · <kbd>T</kbd> 텍스트 수정 · <kbd>C</kbd> Codex 제안 받기 · <kbd>↑</kbd><kbd>↓</kbd> 이동<br>
          견본(확실한 줄): <kbd>S</kbd> 지금 화자로 견본 · <kbd>Shift</kbd>+<kbd>1</kbd>~<kbd>${codes.length}</kbd> 그 사람으로 고치고 견본</div>`}</div>
      <div class="review">${items.map((it, k) => `
        <div class="item p${it.priority} ${k === i ? "cur" : ""} ${it.done ? "done" : ""}" data-k="${k}">
          <div class="top"><span>${it.n}행 · ${esc(it.start)}${picking ? "" : ` · ${it.priority}순위`}${it.sample ? ' · <b class="ok">견본</b>' : ""}${it.skipped ? " · 건너뜀" : ""}</span><span>목소리 ${esc(it.voice)}${it.gemini ? ` · Gemini ${esc(it.gemini)}` : ""}</span></div>
          <div><span class="spk ${it.new_speaker ? "changed" : ""}">${esc(speakerOf(it) || "(노래)")}</span>
            ${CAST[speakerOf(it)] ? `<span class="mute">${CAST[speakerOf(it)]}</span>` : ""}</div>
          <div class="es">${esc(it.new_es ?? it.es)}</div>
          <div class="ko">${esc(it.ko || "(받아쓰기 없음)")}</div><div class="en">${esc(it.en)}</div>
          ${it.codex && it.codex.length ? `<div class="codex"><kbd>C</kbd> Codex 제안: ${it.codex.map((c) => c.speaker
            ? `화자 → <b>${esc(c.speaker)}</b>` : `<b>${esc(c.es)}</b>`).join(" · ")}</div>` : ""}
          <div class="why">${esc(it.reasons)}</div>
        </div>`).join("")}</div>`;
    $("#apply").onclick = applyAll;
    document.querySelectorAll(".item").forEach((el) => el.onclick = () => { i = +el.dataset.k; draw(); play(); });
    const cur = document.querySelector(".item.cur");
    if (cur) cur.scrollIntoView({ block: "center" });
  };
  const play = () => { if (!items[i]) return; audio.src = `/api/jobs/${slug}/${ep}/clip/${items[i].n}.wav`; audio.play().catch(() => {}); };
  const save = (patch) => {
    // 현재 행을 갱신하고 바로 다음 행으로 이동한다. 요청은 백그라운드에서 완료되므로
    // 키를 빠르게 연달아 눌러도 같은 행에 두 번 적용되지 않는다.
    const it = items[i];
    const body = { n: it.n, speaker: "speaker" in patch ? patch.speaker : it.new_speaker ?? null, es: patch.es ?? it.new_es ?? null,
      action: patch.action || "change", sample: patch.sample ?? it.sample ?? false };
    Object.assign(it, { done: true, new_speaker: body.speaker, new_es: body.es, sample: body.sample });
    if (i < items.length - 1) i++;
    draw(); play();
    api(`/api/jobs/${slug}/${ep}/corrections`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .catch((e) => { it.done = false; $("#msg").innerHTML = `<span class="err">${it.n}행 저장 실패: ${esc(e.message)}</span>`; });
  };
  const applyAll = async () => {
    $("#msg").textContent = "반영하고 학습 점검 중… (번역 규칙 제안이 있으면 30초쯤 걸려요)";
    try {
      const r = await api(`/api/jobs/${slug}/${ep}/apply`, { method: "POST" });
      $("#msg").innerHTML = r.error ? `<span class="err">${esc(r.error)}</span>`
        : `완료 · ${esc(r.file)} · 남은 확인 ${r.remaining}행 · 학습 점검: ${{ saved: `견본 ${r.learned}개 학습`, not_saved: "정확도가 떨어져 학습 안 함", nothing_new: "새 견본 없음", skipped: "건너뜀" }[r.learning.status] || r.learning.status}`;
    } catch (e) { $("#msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  };
  document.onkeydown = async (e) => {
    if (!/^#\/(review|samples)/.test(location.hash) || e.target.tagName === "TEXTAREA" || e.target.tagName === "INPUT") return;
    const map = { ...keyCode, [guideKey]: info.guide || "GUÍA" };
    const digit = (e.code || "").startsWith("Digit") ? e.code.slice(5) : null;
    const pick = (code, sample) => code === items[i].speaker
      ? save({ speaker: null, action: "confirm", sample }) : save({ speaker: code, action: "change", sample });
    if (picking) {
      if (e.key === "Enter") { e.preventDefault(); save({ action: items[i].new_speaker ? "change" : "confirm", sample: true }); }
      else if (digit && keyCode[digit]) { e.preventDefault(); pick(keyCode[digit], true); }
      else if (e.key.toLowerCase() === "x") {
        e.preventDefault();
        const it = items[i];
        Object.assign(it, { done: true, skipped: true });
        if (i < items.length - 1) i++;
        draw(); play();
        api(`/api/jobs/${slug}/${ep}/samples/skip/${it.n}`, { method: "POST" }).catch(() => { it.done = false; });
      }
      else if (e.key === " ") { e.preventDefault(); play(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); i = Math.min(items.length - 1, i + 1); draw(); play(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); i = Math.max(0, i - 1); draw(); play(); }
      return;
    }
    if (e.shiftKey && digit && keyCode[digit]) { e.preventDefault(); pick(keyCode[digit], true); }
    else if (e.key.toLowerCase() === "s") { e.preventDefault(); save({ action: items[i].new_speaker ? "change" : "confirm", sample: true }); }
    else if (!e.shiftKey && map[e.key]) { e.preventDefault(); save({ speaker: map[e.key] === items[i].speaker ? null : map[e.key], action: map[e.key] === items[i].speaker ? "confirm" : "change" }); }
    else if (e.key === typeKey) { const role = prompt(`이름·역할명 (출연자: ${Object.keys(CAST).join(", ")} · 역할 예: MESERO 1)`, ""); if (role) save({ speaker: role.trim().toUpperCase() }); }
    else if (e.key === "Enter") { e.preventDefault(); save({ action: "confirm" }); }
    else if (e.key.toLowerCase() === "c" && items[i].codex && items[i].codex.length) {
      e.preventDefault();
      const patch = { action: "change" };
      for (const c of items[i].codex) { if (c.speaker) patch.speaker = c.speaker; if (c.es) patch.es = c.es; }
      save(patch);
    }
    else if (e.key === " ") { e.preventDefault(); play(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); i = Math.min(items.length - 1, i + 1); draw(); play(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); i = Math.max(0, i - 1); draw(); play(); }
    else if (e.key.toLowerCase() === "t") {
      e.preventDefault();
      const text = prompt("대사 텍스트 수정", items[i].new_es ?? items[i].es);
      if (text !== null && text.trim()) save({ es: text.trim() });
    }
  };
  draw(); play();
}

// ---------- 에이전트가 제목에서 작품 카드를 작성하는 화면 ----------
async function agentPage() {
  clearInterval(timer);
  here = { page: "agent", slug: null, ep: null };
  const s = await services();
  const agents = (s?.agents || []).slice().sort((a, b) => (b.at || 0) - (a.at || 0));
  const label = (a) => a.status === "drafting" ? ["조사 중", "run"] : a.approved ? ["승인됨", "ok"] : a.status === "failed" ? ["실패", "bad"] : ["승인 대기", "wait"];
  $("#app").innerHTML = `
    <div class="hero"><h1>🤖 작품 조사 에이전트</h1>
      <p>제목만 넣으면 독립된 AI 에이전트가 인터넷에서 작품을 조사해요. 출연자·배역, 나이와 관계, 서로 부르는 호칭, 공식 이름 표기, 코너와 용어를 찾고,
        다른 사이트로 한 번 더 확인한 뒤 <b>작품 카드</b>(화자 코드·말투 지침)를 만들어요. 확인하고 승인하면 바로 회차를 넣을 수 있어요.</p>
      <div class="ask"><input type="text" id="title" placeholder="작품 제목" autofocus>
        <select id="lang_code" title="더빙할 언어">${(s?.langs || [{ code: "es-MX", label: "스페인어 (멕시코)" }]).map((l) => `<option value="${esc(l.code)}">${esc(l.label)}</option>`).join("")}</select>
        <button id="go">조사 시작</button></div>
      <div class="what"><span>👥 인물·관계</span><span>🔤 공식 표기·제목</span><span>🎬 형식·용어</span><span>✅ 다른 사이트로 교차 확인</span><span>📝 작품 카드 초안</span></div></div>
    <p id="msg" class="mute"></p>
    <details class="card"><summary><b>자료 더 넣기 (선택)</b> <span class="mute">드라마 보이스모델 시트, 링크, 아시는 정보가 있으면</span></summary>
      <div class="row"><label>종류 <select id="kind"><option value="">에이전트가 판단</option><option value="예능">예능</option><option value="드라마">드라마</option></select></label>
        <label>영문 짧은 이름 <input type="text" id="slug" placeholder="비우면 자동" style="width:200px"></label></div>
      <p><b>링크</b> <span class="mute">한 줄에 하나</span><br><textarea id="links" rows="3" style="width:100%"></textarea></p>
      <p><b>붙여 넣을 글</b><br><textarea id="notes" rows="4" style="width:100%"></textarea></p>
      <p><b>파일</b> <span class="mute">보이스모델 시트(xlsx), PDF, Word, 텍스트</span><br><input type="file" id="files" multiple></p></details>
    <div class="card"><h2>에이전트가 만든 작품 카드<span>${agents.length}개</span></h2>
      ${agents.length ? `<div class="cardlist">${agents.map((a) => { const [t, c] = label(a);
        return `<a href="#/show/${esc(a.slug)}"><b>${esc(a.title)}</b><div class="row" style="margin-top:6px"><span class="chip ${c}">${t}</span>
          <span class="mute">${a.at ? new Date(a.at * 1000).toLocaleDateString("ko-KR") : ""}</span></div></a>`; }).join("")}</div>`
      : '<span class="mute">아직 없어요</span>'}</div>`;
  const go = async () => {
    if (!$("#title").value.trim()) { $("#msg").innerHTML = '<span class="err">제목을 적어 주세요.</span>'; $("#title").focus(); return; }
    const form = new FormData();
    for (const k of ["title", "kind", "slug", "links", "notes", "lang_code"]) form.append(k, $("#" + k).value);
    [...$("#files").files].forEach((f) => form.append("files", f));
    $("#go").disabled = true; $("#msg").textContent = "에이전트를 보내는 중…";
    try { const r = await api("/api/shows", { method: "POST", body: form }); location.hash = `#/show/${r.slug}`; }
    catch (e) { $("#msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; $("#go").disabled = false; }
  };
  $("#go").onclick = go;
  $("#title").onkeydown = (e) => { if (e.key === "Enter") go(); };
}

const CHECK_TEXT = { "확인": ["✅ 2곳 확인", ""], "다름": ["⚠️ 출처끼리 다름", "warn"], "못 찾음": ["❔ 1곳뿐", "mute"], "공식": ["✅ 공식", ""] };
function checkMark(c) {
  if (!c || !CHECK_TEXT[c.status]) return "";
  const [label, cls] = CHECK_TEXT[c.status];
  const link = c.url ? ` <a href="${esc(c.url)}" target="_blank" rel="noopener">두 번째 출처</a>` : "";
  return `<span class="${cls}" title="${esc(c.note_ko || "")}">${label}</span>${link}${c.status === "다름" && c.note_ko ? `<br><span class="mute">${esc(c.note_ko)}</span>` : ""}`;
}
function checkSummary(r) {
  const c = r.check || {};
  return c.checked ? `<p class="mute">교차 확인 ${c.checked}건: 2곳 확인 ${c["확인"] || 0} · 출처끼리 다름 ${c["다름"] || 0} · 1곳뿐 ${c["못 찾음"] || 0}</p>` : "";
}

const WORKER_ICON = { people: "👥", names: "🔤", format: "🎬" };
function agentLive(st) {
  const stages = [["read", "자료 읽기"], ["research", "인터넷 조사"], ["check", "교차 확인"], ["draft", "작품 카드 작성"]];
  const at = Math.max(0, stages.findIndex(([k]) => k === st.stage));
  const workers = st.workers || {};
  const names = ["people", "names", "format"];
  const c = st.check || {};
  return `<div class="stepper">${stages.map(([k, label], i) => `<div class="st ${i < at ? "done" : i === at ? "now" : ""}">
      <div class="c">${i < at ? "✓" : i + 1}</div><div class="t"><b>${label}</b><small>${
        k === "research" ? "3명이 나눠서 동시에" : k === "check" ? (c.checked ? `${c.checked}건 · 확인 ${c["확인"] || 0}` : "다른 사이트에서 다시") : k === "draft" ? "opus" : "주신 자료"}</small></div>
      ${i < stages.length - 1 ? '<div class="ln"></div>' : ""}</div>`).join("")}</div>
    <div class="workers">${names.map((n) => { const w = workers[n] || { label: { people: "인물·관계", names: "공식 표기·제목", format: "형식·용어" }[n], state: at > 1 ? "done" : "running" };
      return `<div class="worker ${w.state}"><b>${WORKER_ICON[n]} ${esc(w.label)}</b>
        <div class="n">${w.state === "done" ? `${w.findings ?? "✓"}<small class="mute"> 건</small>` : w.state === "failed" ? "실패" : '<span class="pulse" style="background:var(--acc)"></span>'}</div>
        <span class="mute">${w.state === "done" ? `검색 ${w.searched ?? "-"}번` : w.state === "failed" ? "다시 시도하면 이것만 다시 해요" : "조사 중…"}</span></div>`; }).join("")}</div>`;
}

function profileView(p) {      // 에이전트 도입 전 작품은 현재 카드를 읽기 전용으로 표시한다.
  return `<div class="card"><h2>작품 카드<span>에이전트 이전에 만든 작품 · 보기 전용</span></h2>
      <p class="mute" style="margin-top:0">${esc(p.program)}</p>
      <div class="people">${p.cast.map((c) => `<div class="person"><div class="ph"><span class="code" style="font-weight:700;font-size:18px">${esc(c.code)}</span>
        <div class="names"><b>${esc(c.name_ko)}</b> <span class="mute">${esc(langKo)} 표기 ${esc(c.es)}</span></div></div>
        ${c.aliases.length ? `<div class="mute">부르는 말: ${esc(c.aliases.join(", "))}</div>` : ""}
        ${c.description_ko ? `<p style="margin:6px 0 0">${esc(c.description_ko)}</p>` : ""}</div>`).join("")}</div>
      <p class="mute">안내자 코드 ${esc(p.guide_code)} · 출연자 아닌 사람: ${esc(p.non_cast)}</p>
      ${p.relations ? `<details><summary>관계·말투</summary><p>${esc(p.relations)}</p></details>` : ""}</div>`;
}
const CONF = { alta: "높음", media: "보통", baja: "낮음" };
let langKo = "스페인어";            // 현재 작품 화면에 표시할 언어(스페인어 또는 포르투갈어)
function personCard(c, k) {
  const src = c.sources || [];
  return `<div class="person" data-k="${k}">
    <div class="ph"><input data-f="code" class="code" value="${esc(c.code)}" placeholder="코드" title="시트의 화자 칸에 들어가는 코드">
      <div class="names"><label>한국어 이름<input data-f="name_ko" value="${esc(c.name_ko)}"></label>
        <label>${esc(langKo)} 표기<input data-f="es" value="${esc(c.es)}"></label></div>
      <div class="side"><label class="fixed"><input type="checkbox" data-f="main" ${c.main ? "checked" : ""}> 고정 출연</label>
        <button class="x" data-del="${k}">빼기</button></div></div>
    <label class="fl">부르는 말 <span>(쉼표로 구분 · 대사에서 누구를 부르는지 판단에 써요)</span><input data-f="aliases" value="${esc((c.aliases || []).join(", "))}"></label>
    <label class="fl">설명<textarea data-f="description_ko" rows="3">${esc(c.description_ko || "")}</textarea></label>
    <div class="src" title="${esc(src.join(", "))}">${src.length ? `근거 ${src.length}건 (${esc(src.slice(0, 4).join(", "))}${src.length > 4 ? " …" : ""})` : "직접 입력"} · 확신 ${CONF[c.confidence] || esc(c.confidence || "")}</div>
  </div>`;
}

async function showPage(slug) {
  clearInterval(timer);
  here = { page: "show", slug, ep: null };
  let st;
  try { st = await api(`/api/shows/${slug}`); } catch (e) { $("#app").innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  if (st.status === "drafting") {
    if ($("#agent_live") && $("#app").dataset.slug === slug) {
      $("#agent_live").innerHTML = agentLive(st);    // 진행 상태만 갱신해 아래에서 선택 중인 파일을 유지한다.
    } else {
      services();
      $("#app").dataset.slug = slug;
      $("#app").innerHTML = `<div class="head"><h1>🤖 ${esc(st.title || slug)}</h1><span class="chip run">에이전트 조사 중</span><span class="tag">🌐 ${esc(st.lang_label || "")}</span></div>
        <div class="card"><h2>에이전트가 일하는 중<span>보통 5~8분 · 이 화면은 저절로 바뀌어요</span></h2><div id="agent_live">${agentLive(st)}</div></div>
        <div id="episode"></div>`;
      episodeCard(slug, st);
    }
    timer = setTimeout(() => { if (location.hash === `#/show/${slug}`) showPage(slug); }, 4000);
    return;
  }
  services();
  $("#app").dataset.slug = "";
  const r = st.draft, d = r ? r.draft : null;
  const sources = r ? r.sources : [];
  langKo = st.lang_ko || "스페인어";
  const [chipText, chipCls] = st.approved ? ["승인됨", "ok"] : st.status === "failed" ? ["실패", "bad"] : ["승인 대기", "wait"];
  $("#app").innerHTML = `
    <div class="head"><h1>${esc(d?.title_ko || st.title || slug)}</h1><span class="chip ${chipCls}">${chipText}</span>
      ${d ? `<span class="tag">${d.kind === "drama" ? "드라마" : d.kind === "variety" ? "예능" : "기타"}</span>` : ""}
      <span class="tag" title="더빙 언어">🌐 ${esc(st.lang_label || "스페인어 (멕시코)")}</span><span class="sp"></span>
      ${st.approved ? `<a class="btn" href="#/">＋ 회차 넣기</a>` : ""}</div>
    ${st.status === "failed" ? `<div class="card"><p class="err">${esc(st.error)}</p><button id="retry">다시 시도</button></div>` : ""}
    ${d && d.identity_ko ? `<div class="ident"><span>🔎</span><div><div class="mute">에이전트가 찾은 작품</div><b>${esc(d.identity_ko)}</b></div>
      <span class="mute">다른 작품이면 에이전트에서 제목을 더 자세히 넣어 다시 조사하세요 (예: 방송사·연도)</span></div>` : ""}
    ${!d && st.profile_view ? profileView(st.profile_view) : ""}
    ${d ? `<div class="card"><h2>요약</h2><p style="margin-top:0">${esc(d.summary_ko)}</p><p class="mute">말투: ${esc(d.tone_ko)}</p><p class="mute" style="margin-bottom:0">관계: ${esc(d.relations_ko)}</p></div>` : ""}
    ${r && r.web && r.web.length ? `<div class="card"><h2>에이전트 조사<span>근거 ${r.web.length}건 · 주신 자료가 우선</span></h2>
      <div class="workers" style="margin-top:0">${Object.entries(r.workers || {}).map(([n, w]) => `<div class="worker ${w.error ? "failed" : "done"}"><b>${WORKER_ICON[n] || ""} ${esc(w.label)}</b>
        <div class="n">${w.error ? "실패" : `${w.findings}<small class="mute"> 건</small>`}</div></div>`).join("")}</div>
      ${checkSummary(r)}
      <details><summary>찾은 내용 보기</summary><table>${r.web.map((w) => `<tr><td>${w.id}</td><td>${esc(w.topic)}</td><td>${esc(w.fact_ko)}</td>
        <td class="mute">${esc(w.source_kind)} · ${esc(w.confidence)}</td><td><a href="${esc(w.url)}" target="_blank" rel="noopener">출처</a></td>
        <td>${checkMark(w.check)}</td></tr>`).join("")}</table>
      <p class="mute">검색어: ${esc((r.searched || []).join(" · "))}</p></details></div>` : ""}
    ${sources.length ? `<div class="card"><h2>주신 자료</h2>
      <table>${sources.map((x) => `<tr><td>${x.id}</td><td>${esc(x.name)}</td><td>${x.ok ? `✅ ${x.chars.toLocaleString()}자${x.cut ? " (앞부분만)" : ""}` : `<span class="err">✗ ${esc(x.error)}</span>`}</td></tr>`).join("")}</table>
      ${sources.some((x) => !x.ok) ? '<p class="warn">못 읽은 링크는 내용을 복사해서 아래 "자료 더 넣기"에 붙여 넣어 주세요.</p>' : ""}</div>` : ""}
    ${d ? `
    ${d.questions_ko.length ? `<div class="card"><h2>에이전트 질문<span>찾지 못했거나 출처끼리 다른 것 · 아는 만큼 답해 주세요</span></h2>
      <ol style="margin:0;padding-left:20px">${d.questions_ko.map((q, k) => `<li style="margin-bottom:10px">${esc(q)}<br><textarea data-q="${k}" rows="2" style="width:100%;margin-top:4px"></textarea></li>`).join("")}</ol></div>` : ""}
    <details class="card"><summary><b>자료 더 넣기</b> <span class="mute">답변·링크·글·파일을 넣으면 초안을 다시 정리해요 (끝난 조사는 다시 안 함)</span></summary>
      <div class="row"><textarea id="more_links" rows="2" placeholder="링크 (한 줄에 하나)" style="width:100%"></textarea></div>
      <div class="row"><textarea id="more_notes" rows="3" placeholder="붙여 넣을 글" style="width:100%"></textarea></div>
      <div class="row"><input type="file" id="more_files" multiple></div></details>
    <div class="row" style="margin:-4px 0 16px"><button id="redo">질문 답·자료 넣고 다시 정리</button><span id="msg2" class="mute"></span></div>
    <div class="card"><h2>화자 (출연자·인물)<span>${d.kind === "drama" ? "드라마: 극 중 배역 이름" : "예능: 출연자 이름"} · 코드가 시트의 화자 칸에 들어가요</span></h2>
      <div class="people" id="cast">${d.cast.map((c, k) => personCard(c, k)).join("")}</div>
      <div class="row"><button id="addrow">＋ 인물 추가</button></div></div>
    <details class="card"><summary><b>번역 지시와 말투 지침서</b> <span class="mute">에이전트가 쓴 그대로 · 고칠 때만 열기</span></summary>
      <p>작품 설명 <input id="program_es" value="${esc(d.program_es)}" style="width:100%"></p>
      <p>관계 <textarea id="relations_es" rows="3" style="width:100%">${esc(d.relations_es)}</textarea></p>
      <p>출연자 아닌 사람 <textarea id="non_cast_es" rows="2" style="width:100%">${esc(d.non_cast_es)}</textarea></p>
      <p>안내자 코드 <input id="guide_code" value="${esc(d.guide_code)}" style="width:120px"> <span class="mute">비우면 언어 기본값 (스페인어 GUÍA · 포르투갈어 GUIA)</span></p>
      <p>말투 지침서 <span class="mute">(공통 ${esc(st.lang_label || "스페인어 (멕시코)")} 규칙은 따로 있어요)</span><textarea id="style_md" rows="16" style="width:100%;font-family:monospace;font-size:13px">${esc(d.style_md)}</textarea></p></details>
    <div class="card">${st.problems && st.problems.length ? `<p class="err" style="margin-top:0">${st.problems.map(esc).join("<br>")}</p>` : ""}
      <div class="row" style="margin-top:0"><button class="primary" id="approve">${st.approved ? "다시 승인 (덮어쓰기)" : "승인하고 작품 만들기"}</button><span id="msg" class="mute"></span></div>
      <p class="mute" style="margin-bottom:0">승인하면 작품이 생기고, 아래에 넣어 둔 첫 회차가 바로 시작돼요. 승인 전에는 어떤 회차도 처리하지 않아요.</p></div>` : ""}
    <div id="episode"></div>`;
  episodeCard(slug, st);
  const retry = $("#retry");
  if (retry) retry.onclick = async () => {
    retry.disabled = true;
    await api(`/api/shows/${slug}/materials`, { method: "POST", body: new FormData() });
    showPage(slug);
  };
  if (!d) return;
  const collect = () => {
    const cast = [...document.querySelectorAll("#cast [data-k]")].map((tr) => {
      const orig = d.cast[+tr.dataset.k] || { description_ko: "", sources: [], confidence: "media" };
      const v = (f) => tr.querySelector(`[data-f="${f}"]`);
      return { ...orig, code: v("code").value.trim().toUpperCase(), name_ko: v("name_ko").value.trim(),
        aliases: v("aliases").value.split(",").map((a) => a.trim()).filter(Boolean), es: v("es").value.trim(), main: v("main").checked,
        description_ko: v("description_ko").value.trim() };
    });
    return { ...d, cast, program_es: $("#program_es").value, relations_es: $("#relations_es").value, non_cast_es: $("#non_cast_es").value,
      guide_code: $("#guide_code").value.trim(), style_md: $("#style_md").value };
  };
  document.querySelectorAll("[data-del]").forEach((b) => b.onclick = () => b.closest("[data-k]").remove());
  $("#addrow").onclick = () => {
    d.cast.push({ code: "", name_ko: "", aliases: [], es: "", description_ko: "", main: false, sources: [], confidence: "alta" });
    const k = d.cast.length - 1;
    $("#cast").insertAdjacentHTML("beforeend", personCard(d.cast[k], k));
    $(`[data-del="${k}"]`).onclick = (e) => e.target.closest("[data-k]").remove();
    $(`[data-k="${k}"] [data-f="code"]`).focus();
  };
  $("#redo").onclick = async () => {
    const answers = [...document.querySelectorAll("[data-q]")].filter((t) => t.value.trim())
      .map((t) => `질문: ${d.questions_ko[+t.dataset.q]}\n답: ${t.value.trim()}`).join("\n\n");
    const form = new FormData();
    form.append("links", $("#more_links").value);
    form.append("notes", [answers && `## 질문에 대한 답 (사용자)\n${answers}`, $("#more_notes").value].filter(Boolean).join("\n\n"));
    [...$("#more_files").files].forEach((f) => form.append("files", f));
    $("#redo").disabled = true; $("#msg2").textContent = "올리는 중…";
    try { await api(`/api/shows/${slug}/materials`, { method: "POST", body: form }); showPage(slug); }
    catch (e) { $("#msg2").innerHTML = `<span class="err">${esc(e.message)}</span>`; $("#redo").disabled = false; }
  };
  $("#approve").onclick = async () => {
    $("#approve").disabled = true;
    try {
      const res = await api(`/api/shows/${slug}/approve`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(collect()) });
      if (res.started) { location.hash = `#/job/${res.started.show}/${res.started.ep}`; return; }
      $("#msg").innerHTML = '<span class="ok">승인했어요. 아래 "첫 회차 넣기"나 "＋ 새 회차 넣기"에서 회차를 넣으면 바로 시작해요.</span>';
      services();
    } catch (e) { $("#msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
    $("#approve").disabled = false;
  };
}

function episodeCard(slug, st) {
  const box = $("#episode");
  if (!box) return;
  const w = st.waiting_episode;
  box.innerHTML = `<div class="card"><h2>${st.approved ? "회차 넣기" : "첫 회차 미리 넣어 두기"}<span>영상(필수) · 템플릿 xlsx · 영어/번역 초벌 SRT</span></h2>
    <p class="mute" style="margin-top:0">${st.approved ? "승인된 작품이에요. 넣으면 바로 시작해요." : "작품 카드를 승인할 때까지 기다렸다가, 승인하는 순간 자동으로 시작해요."}</p>
    ${w ? `<p class="ok">대기 중: EP${pad(w.ep)} · ${w.files.map(esc).join(" · ")}</p>` : ""}
    <div class="row"><input type="file" id="ep_files" multiple>
      <label>회차 <input type="number" id="ep_no" min="1" max="99" style="width:70px" value="${w ? w.ep : ""}"></label>
      <button id="ep_go" ${w ? "disabled" : ""}>넣기</button><span id="ep_msg" class="mute"></span></div></div>`;
  $("#ep_go").onclick = async () => {
    const chosen = [...$("#ep_files").files];
    if (!chosen.length) { $("#ep_msg").innerHTML = '<span class="err">파일을 골라 주세요.</span>'; return; }
    const form = new FormData();
    chosen.forEach((f) => form.append("files", f));
    form.append("ep", $("#ep_no").value || guessEp(chosen.map((f) => f.name)));
    $("#ep_go").disabled = true; $("#ep_msg").textContent = "올리는 중… (영상이 크면 몇십 초)";
    try {
      const res = await api(`/api/shows/${slug}/episode`, { method: "POST", body: form });
      if (!res.waiting) { location.hash = `#/job/${res.show}/${res.ep}`; return; }
      st.waiting_episode = { ep: res.ep, files: chosen.map((f) => f.name) };
      episodeCard(slug, st);
    } catch (e) { $("#ep_msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; $("#ep_go").disabled = false; }
  };
}

// ---------- 설계 노트 ----------
async function designPage() {
  here = { page: "design", slug: null, ep: null };
  services();
  let d;
  try { d = await api("/api/design"); } catch (e) { $("#app").innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const all = d.groups.flatMap((g) => g.items);
  const card = (it) => `<details class="dn ${it.star ? "star" : ""}"><summary><b>${esc(it.title)}</b>
      ${it.star ? '<span class="tag own">직접 설계</span>' : ""}${it.switch ? `<span class="tag">스위치: ${esc(it.switch_label)}</span>` : ""}
      <span class="what">${esc(it.what)}</span></summary>
      <dl><dt>어떻게</dt><dd>${esc(it.how)}</dd><dt>왜 · 디테일</dt><dd>${esc(it.why)}</dd>
      ${it.value ? `<dt>현재 값</dt><dd>${esc(it.value)}</dd>` : ""}<dt>코드</dt><dd class="mute">${esc(it.where)}</dd>
      ${it.links ? `<dt>근거</dt><dd>${it.links.map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(u.replace("https://", ""))}</a>`).join("<br>")}</dd>` : ""}</dl></details>`;
  $("#app").innerHTML = `
    <div class="head"><h1>설계 노트</h1><span class="sp"></span>
      <button id="dn_open">모두 펼치기</button><label class="opt"><input type="checkbox" id="dn_star"> 직접 설계만</label></div>
    <p class="lead">이 툴에 들어간 기술·설계·디테일을 하나씩 정리했어요. 제목을 누르면 어떻게·왜가 펼쳐져요.
      전체 ${all.length}개 · 직접 설계 ${all.filter((i) => i.star).length}개</p>
    ${d.groups.map((g) => `<div class="card dn-group"><h2>${esc(g.name)}<span class="dn-count" data-all="${g.items.length}" data-star="${g.items.filter((i) => i.star).length}">항목 ${g.items.length}개 · 직접 설계 ${g.items.filter((i) => i.star).length}개</span></h2>${g.items.map(card).join("")}</div>`).join("")}`;
  $("#dn_open").onclick = () => {
    const open = $("#dn_open").textContent === "모두 펼치기";
    document.querySelectorAll("details.dn").forEach((x) => { x.open = open; });
    $("#dn_open").textContent = open ? "모두 접기" : "모두 펼치기";
  };
  $("#dn_star").onchange = () => {
    const only = $("#dn_star").checked;
    document.querySelectorAll("details.dn").forEach((x) => { x.style.display = only && !x.classList.contains("star") ? "none" : ""; });
    document.querySelectorAll(".dn-group").forEach((g) => { g.style.display = [...g.querySelectorAll("details.dn")].some((x) => x.style.display !== "none") ? "" : "none"; });
    document.querySelectorAll(".dn-count").forEach((c) => {
      c.textContent = only ? `직접 설계 ${c.dataset.star}개 (전체 ${c.dataset.all}개 중)` : `항목 ${c.dataset.all}개 · 직접 설계 ${c.dataset.star}개`;
    });
  };
}

// ---------- 화면 경로 처리 ----------
function route() {
  document.onkeydown = null;
  clearInterval(timer); clearTimeout(timer);
  const h = location.hash;
  let m;
  if ((m = h.match(/^#\/job\/([\w-]+)\/(\d+)/))) return job(m[1], +m[2]);
  if ((m = h.match(/^#\/review\/([\w-]+)\/(\d+)\/(\d)/))) return review(m[1], +m[2], +m[3]);
  if ((m = h.match(/^#\/samples\/([\w-]+)\/(\d+)/))) return review(m[1], +m[2], 0, "samples");
  if (h === "#/agent" || h === "#/new-show") return agentPage();
  if (h === "#/design") return designPage();
  if ((m = h.match(/^#\/show\/([\w-]+)/))) return showPage(m[1]);
  return home();
}
window.onhashchange = route;
window.addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });
route();
setInterval(services, 30000);
