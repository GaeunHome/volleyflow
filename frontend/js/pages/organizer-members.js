// The local API on a development machine, production elsewhere; see
// apiBase.
const API_BASE = apiBase();
// The club is chosen from the top bar, as on the member page.
mountClubChip(document.getElementById("club-chip"), document.getElementById("club-picker"));
const LIFF_ID = "2011156233-6CouG6VI";
let currentSeason = null;

const identityReady = (async function initIdentity() {
  const identified = await initLiffIdentity(API_BASE, LIFF_ID);
  if (identified) {
    paintSelfAvatar(document.getElementById("avatar-btn"), identified);
  }
  return identified;
})();
document.getElementById("avatar-btn").addEventListener("click", () => {
  location.href = "profile.html";
});

let selectedContext = null;
let loaderTimer = null;
let rosterEditing = false;
let movingPlayerId = null;
let movingPlayerTimer = null;
const rosterWrites = new Set();

function setMembersLoading(loading) {
  const loader = document.getElementById("members-loader");
  const content = document.getElementById("members-content");
  const text = document.getElementById("members-loader-text");
  clearTimeout(loaderTimer);
  loaderTimer = null;
  loader.hidden = !loading;
  content.hidden = loading;
  if (!loading) return;
  text.textContent = "載入中…";
  loaderTimer = setTimeout(() => {
    text.textContent = "資料較多，仍在載入…";
  }, 4000);
}

function showMembersError(message) {
  setMembersLoading(false);
  document.getElementById("members-content").hidden = false;
  document.getElementById("join-link-section").hidden = true;
  document.getElementById("requests-section").hidden = true;
  document.getElementById("roster-section").hidden = true;
  document.getElementById("dup-section").hidden = true;
  showPageError(document.getElementById("no-season"), message);
}

async function readPageJson(path) {
  const response = await apiFetch(`${API_BASE}${path}`, {
    headers: authHeader(),
    cache: "no-store",
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (identityLapsed(response.status, body.detail)) {
      restartLineSession(response.status === 401);
    }
    throw new Error(translateApiError(body.detail || response.statusText));
  }
  return body;
}

// The data below the pickers intentionally arrives as one page, rather
// than as several independent sections with their own loading spinners.
identityReady.then((identified) => {
  if (!identified) {
    setMembersLoading(false);
    document.getElementById("members-content").hidden = false;
    document.getElementById("no-season").innerHTML = signInFailureHtml(identified);
    return;
  }
  initClubAndSeasonPickers(
    API_BASE,
    document.getElementById("club-picker"),
    document.getElementById("season-picker"),
    "vf_org_season",
    (seasonId) => {
      const clubId = currentClubId();
      const context = `${clubId || "none"}:${seasonId || "none"}`;
      // The fresh copy after the cached one keeps the same selection: do
      // not redraw.
      if (context === selectedContext) return;
      selectedContext = context;
      rosterEditing = false;
      const hasClub = !!clubId;
      document.getElementById("season-picker-field").hidden = !seasonId;
      document.getElementById("season-picker").hidden = !seasonId;
      loadPage(seasonId);
    },
    (error) => showMembersError(error.message),
    managesClub
  );
});

function renderJoinLink(invite) {
  const section = document.getElementById("join-link-section");
  const body = document.getElementById("join-link-body");
  if (!invite) {
    body.innerHTML = "";
    section.hidden = true;
    return;
  }
  const url = `https://liff.line.me/${LIFF_ID}?invite=${invite.token}`;
  section.hidden = false;
  body.innerHTML =
    `<div class="link-box"><code id="join-link">${escapeHtml(url)}</code>` +
    '<button type="button" onclick="copyJoinLink()">複製</button></div>';
}

// Hide the old club's roster while the new club's seasons load.
document.getElementById("club-picker").addEventListener("change", () => {
  rosterEditing = false;
  setMembersLoading(true);
});

function copyJoinLink() {
  const text = document.getElementById("join-link").textContent;
  if (!text) return;
  navigator.clipboard
    .writeText(text)
    .then(() => toast("已複製連結", "good"))
    .catch(() => toast("複製失敗，請手動選取文字"));
}

let joinRequests = [];
let allClubMembers = [];
let currentPool = [];
const pageLoad = staleGuard();

async function loadPage(seasonId) {
  const clubId = currentClubId();
  const ticket = pageLoad.take();
  document.getElementById("error").textContent = "";
  setPoolExpanded(false);
  setMembersLoading(true);
  try {
    if (!clubId) {
      if (!pageLoad.current(ticket)) return;
      currentSeason = null;
      currentPool = [];
      allClubMembers = [];
      joinRequests = [];
      renderJoinLink(null);
      document.getElementById("requests-section").hidden = true;
      document.getElementById("roster-section").hidden = true;
      document.getElementById("dup-section").hidden = true;
      document.getElementById("no-season").innerHTML = noClubYetHtml();
      setMembersLoading(false);
      return;
    }

    const requests = readPageJson(`/clubs/${clubId}/members?include=pending`);
    const invite = readPageJson(`/clubs/${clubId}/invite`);
    const season = seasonId ? readPageJson(`/seasons/${seasonId}`) : Promise.resolve(null);
    const pool = seasonId ? readPageJson(`/seasons/${seasonId}/join-pool`) : Promise.resolve([]);
    const [clubMembers, inviteData, seasonData, poolData] = await Promise.all([
      requests,
      invite,
      season,
      pool,
    ]);
    if (!pageLoad.current(ticket) || currentClubId() !== String(clubId)) return;

    allClubMembers = clubMembers.filter((member) => member.status === "active");
    joinRequests = clubMembers.filter((member) => member.status === "pending");
    currentSeason = seasonData;
    currentPool = poolData;
    document.getElementById("no-season").innerHTML = seasonData
      ? ""
      : emptyStateHtml(
          "這個球隊尚未開季",
          "固定成員名單是跟著一季走的。可以先分享加入連結，開季後再建立本季名單。",
          { label: "建立第一季", href: "organizer-settings.html" }
        );
    renderJoinLink(inviteData);
    renderRequests();
    document.getElementById("roster-section").hidden = !seasonData;
    if (seasonData) {
      renderMembers(seasonData);
      renderJoinPool();
      renderDuplicates();
    } else {
      document.getElementById("dup-section").hidden = true;
    }
    setMembersLoading(false);
  } catch (error) {
    if (!pageLoad.current(ticket)) return;
    showMembersError(error.message || "暫時無法載入資料");
  }
}

function reloadCurrentPage() {
  rosterEditing = false;
  loadPage(currentSeason ? currentSeason.id : null);
}

function requestGroups() {
  return [
    {
      rows: joinRequests.filter((person) => person.wants_fixed_membership === true),
      title: "申請固定成員",
      detail: "核准後加入本季名單並計入季費",
    },
    {
      rows: joinRequests.filter((person) => person.wants_fixed_membership === false),
      title: "申請臨打成員",
      detail: "核准後只加入球隊",
    },
    {
      rows: joinRequests.filter((person) => person.wants_fixed_membership == null),
      title: "申請加入球隊",
      detail: "尚未指定加入方式",
    },
  ].filter((group) => group.rows.length > 0);
}

function requestRowHtml(person) {
  return `
    <div class="pool-row">
      <span class="pool-who">
        ${avatarHtml(person.name, person.avatar_url)}
        <span>${escapeHtml(person.name)}${genderTag(person.gender)}</span>
      </span>
      <button type="button" class="mini-action" onclick="approveRequest(${person.id}, true, this)">固定</button>
      <button type="button" class="mini-action" onclick="approveRequest(${person.id}, false, this)">臨打</button>
      <button type="button" class="icon-btn remove" title="拒絕" aria-label="拒絕 ${escapeHtml(person.name)}" onclick="declineRequest(${person.id})">−</button>
    </div>`;
}

function renderRequests() {
  const section = document.getElementById("requests-section");
  const count = document.getElementById("requests-count");
  const list = document.getElementById("requests-list");
  section.hidden = false;
  count.textContent = `${joinRequests.length} 人`;
  if (joinRequests.length === 0) {
    list.innerHTML =
      '<div class="request-tree empty"><span class="request-empty">目前沒有待核准的申請</span></div>';
    return;
  }
  const groups = requestGroups();
  list.innerHTML = `<div class="request-tree">${groups
    .map(
      (group) => `
        <section class="request-group">
          <div class="request-title"><strong>${group.title}<small>${group.rows.length} 人</small></strong><span>${group.detail}</span></div>
          <div class="member-list">${group.rows.map(requestRowHtml).join("")}</div>
        </section>`
    )
    .join("")}</div>`;
}

async function approveRequest(playerId, asFixed, btn) {
  const person = joinRequests.find((p) => p.id === playerId);
  if (!person) return;
  const originalName = person.name.replace(/ \(\d+\)$/, "");
  const accountlessMatches = allClubMembers.filter(
    (member) =>
      member.id !== person.id &&
      member.status === "active" &&
      !member.linked &&
      (member.name === person.name || member.name === originalName)
  );
  // Never join identities by name automatically, since two people can
  // share one; offer the organizer an explicit link before approving a
  // duplicate.
  if (accountlessMatches.length === 1) {
    const existing = accountlessMatches[0];
    if (
      confirm(
        `球隊名單已有「${existing.name}」。\n\n這個 LINE 帳號就是同一位成員嗎？確認後會沿用原有名單與帳務。`
      )
    ) {
      const done = markBusy(btn);
      try {
        await postJson(API_BASE, `/clubs/${currentClubId()}/players/${existing.id}/link`, {
          line_player_id: person.id,
        });
        toast(`已將 ${existing.name} 的 LINE 帳號連結到原有名單`, "good");
        reloadCurrentPage();
      } catch (e) {
        done();
        toast(`連結失敗：${e.message}`);
      }
      return;
    }
    if (existing.name === person.name) {
      toast("兩位成員目前同名。請先請申請者在個人資料使用可辨識的名稱，再重新核准。");
      return;
    }
  }
  const toRoster = asFixed && currentSeason && currentSeason.settled_at === null;
  if (
    toRoster &&
    seasonHasStarted(currentSeason) &&
    !confirm(`將「${person.name}」加入本季固定名單後，將記入完整本季季費。確定要繼續嗎？`)
  ) {
    return;
  }
  const done = markBusy(btn);
  try {
    await postJson(API_BASE, `/clubs/${currentClubId()}/members/${playerId}/approve`, {
      as_fixed: asFixed,
    });
  } catch (e) {
    done();
    toast(`核准失敗：${e.message}`);
    return;
  }
  if (toRoster) {
    const attempt = () =>
      postJson(API_BASE, `/seasons/${currentSeason.id}/members`, { player_name: person.name });
    try {
      await attempt();
      toast(`已核准，${person.name} 加入本季固定名單`, "good");
    } catch (e) {
      await offerToRaiseCapacity(e, attempt);
    }
  } else {
    toast(`已核准 ${person.name}`, "good");
  }
  reloadCurrentPage();
}

async function declineRequest(playerId) {
  const person = joinRequests.find((p) => p.id === playerId);
  if (!person || !confirm(`確定要拒絕「${person.name}」加入球隊嗎？`)) return;
  try {
    await deleteJson(API_BASE, `/clubs/${currentClubId()}/members/${playerId}`);
    toast("已拒絕", "good");
  } catch (e) {
    toast(`拒絕失敗：${e.message}`);
  }
  reloadCurrentPage();
}

function renderDuplicates() {
  const section = document.getElementById("dup-section");
  if (!currentSeason) {
    section.hidden = true;
    return;
  }
  // Pending requests are handled by approveRequest, not merged here.
  const activeMembers = allClubMembers.filter((m) => m.status === "active");
  const exactNames = new Set(activeMembers.map((m) => m.name.trim()));
  const byName = new Map();
  for (const m of activeMembers) {
    const name = m.name.trim();
    const numbered = name.match(/^(.*) \((\d+)\)$/);
    // An older naming rule added "(2)" suffixes: treat one as the
    // original name only if that name exists here. Merging still needs
    // confirmation.
    const key = numbered && exactNames.has(numbered[1]) ? numbered[1] : name;
    byName.set(key, [...(byName.get(key) || []), m]);
  }
  const groups = [...byName.values()].filter((g) => g.length > 1);
  section.hidden = groups.length === 0;
  if (section.hidden) return;
  document.getElementById("dup-list").innerHTML = groups
    .map((g) => {
      const keep = keeperOf(g);
      const mergeable = g.filter((m) => m !== keep && !m.linked);
      const action =
        mergeable.length === g.length - 1
          ? `<button type="button" class="mini-action" onclick="mergeDuplicates(${keep.id}, [${mergeable.map((m) => m.id).join(",")}])">合併</button>`
          : '<span class="hint">不只一個有 LINE 帳號，無法合併</span>';
      return `
        <div class="pool-row">
          <span class="pool-who">
            ${avatarHtml(g[0].name, g[0].avatar_url)}
            <span>${escapeHtml(g[0].name)} ×${g.length}</span>
          </span>
          ${action}
        </div>`;
    })
    .join("");
}

// Kept: whoever has LINE, else whoever is on the roster, else the oldest.
function keeperOf(group) {
  const onRoster = new Set(currentSeason.members.map((m) => m.id));
  return (
    group.find((m) => m.linked) ||
    group.find((m) => onRoster.has(m.id)) ||
    group.reduce((a, b) => (a.id < b.id ? a : b))
  );
}

async function mergeDuplicates(keepId, duplicateIds) {
  const keep = allClubMembers.find((m) => m.id === keepId);
  const question = `把 ${duplicateIds.length + 1} 個「${keep.name}」合併成一個人嗎？\n\n報名、請假和帳務都會算在同一個人身上，合併後無法分開。`;
  if (!confirm(question)) return;
  try {
    for (const id of duplicateIds) {
      await postJson(API_BASE, `/clubs/${currentClubId()}/players/${keepId}/merge`, {
        duplicate_id: id,
      });
    }
    toast("已合併", "good");
  } catch (e) {
    toast(`合併失敗：${e.message}`);
  }
  reloadCurrentPage();
}

// Names come from LINE and must be escaped; see escapeHtml.
function poolRowHtml(p) {
  const controls = rosterWrites.has(p.id)
    ? '<span class="roster-write-state"><i class="spinner sm" aria-label="儲存中"></i></span>'
    : canEditRoster()
      ? `
      <button type="button" class="icon-btn add" title="加入本季固定名單" aria-label="加入本季固定名單" onclick="promoteFromPool(${p.id})">＋</button>
      <button type="button" class="icon-btn remove" title="移出球隊" aria-label="移出球隊" onclick="removeFromClub(${p.id})">−</button>`
      : "";
  return `
    <div class="pool-row${movingPlayerId === p.id ? " roster-row-entering" : ""}" data-player-id="${p.id}">
      <span class="pool-who">
        ${avatarHtml(p.name, p.avatar_url)}
        <span>${escapeHtml(p.name)}${genderTag(p.gender)}${guestTag(p)}</span>
      </span>
      ${controls}
    </div>
  `;
}

function renderJoinPool() {
  const poolSection = document.getElementById("pool-section");
  const list = document.getElementById("pool-list");
  const others = currentPool || [];
  // Keep an empty 其他成員 group while the roster can be edited, as the place
  // to add a visitor.
  poolSection.hidden =
    !currentSeason ||
    currentSeason.settled_at !== null ||
    (others.length === 0 && !canEditRoster());
  if (poolSection.hidden) return;
  document.getElementById("pool-count").textContent = `(${others.length})`;
  list.innerHTML = others.length
    ? others.map(poolRowHtml).join("")
    : '<div class="empty">尚無其他成員</div>';
  document.getElementById("guest-button").hidden = !canEditRoster();
}

const poolToggle = document.getElementById("pool-toggle");
poolToggle.addEventListener("click", () => {
  setPoolExpanded(poolToggle.getAttribute("aria-expanded") !== "true");
});

function setPoolExpanded(expanded) {
  document.getElementById("pool-content").hidden = !expanded;
  poolToggle.setAttribute("aria-expanded", String(expanded));
}

/** Redraws the roster lists in place after a correction: the write's
 * response is enough to move the row without reloading the page or
 * leaving edit mode.
 */
function renderRosterLists(enteringId = null) {
  movingPlayerId = enteringId;
  renderMembers(currentSeason);
  renderJoinPool();
  renderDuplicates();
  if (rosterEditing) setPoolExpanded(true);
  clearTimeout(movingPlayerTimer);
  if (enteringId === null) return;
  movingPlayerTimer = setTimeout(() => {
    movingPlayerId = null;
    document.querySelectorAll(".roster-row-entering").forEach((row) => {
      row.classList.remove("roster-row-entering");
    });
  }, 220);
}

function addToRosterLocally(member) {
  currentSeason.members = [
    ...currentSeason.members.filter((person) => person.id !== member.id),
    member,
  ];
  currentPool = currentPool.filter((person) => person.id !== member.id);
  renderRosterLists(member.id);
}

function returnToPoolLocally(member) {
  currentSeason.members = currentSeason.members.filter((person) => person.id !== member.id);
  if (!currentPool.some((person) => person.id === member.id)) {
    currentPool = [...currentPool, member];
  }
  renderRosterLists(member.id);
}

function addGuestToPoolLocally(member) {
  currentPool = [...currentPool.filter((person) => person.id !== member.id), member];
  allClubMembers = [
    ...allClubMembers.filter((person) => person.id !== member.id),
    { ...member, role: "member", status: "active" },
  ];
  renderRosterLists(member.id);
}

async function promoteFromPool(playerId) {
  const player = currentPool.find((p) => p.id === playerId);
  if (!player || !canEditRoster() || rosterWrites.has(playerId)) return;
  if (
    seasonHasStarted(currentSeason) &&
    !confirm(`將「${player.name}」加入本季固定名單後，將記入完整本季季費。確定要更正嗎？`)
  ) {
    return;
  }
  rosterWrites.add(playerId);
  addToRosterLocally(player);
  bumpLocalRevision();
  try {
    const added = await enqueueRequest(() =>
      postJson(API_BASE, `/seasons/${currentSeason.id}/members`, { player_name: player.name })
    );
    currentSeason.members = currentSeason.members.map((member) =>
      member.id === playerId ? added : member
    );
    rosterWrites.delete(playerId);
    renderRosterLists();
    const displaced = added.displaced_drop_ins || [];
    const moved = displaced.map(
      (dropIn) => `${describeDate(dropIn.game_date).label}的 ${dropIn.player_name}`
    );
    toast(
      moved.length
        ? `已將 ${added.name} 加入固定名單；${moved.join("、")}已移至候補`
        : `已將 ${added.name} 加入本季固定名單`,
      "good"
    );
  } catch (e) {
    currentSeason.members = currentSeason.members.filter((member) => member.id !== playerId);
    if (!currentPool.some((member) => member.id === playerId))
      currentPool = [...currentPool, player];
    rosterWrites.delete(playerId);
    bumpLocalRevision();
    renderRosterLists(playerId);
    toast(e.message);
  }
}

/** Marks somebody without a LINE account, who cannot act for themselves,
 * so the organizer knows they must.
 */
function guestTag(m) {
  return m.linked ? "" : '<span class="guest-tag">訪客</span>';
}

function genderButtons(m) {
  // Linked members too: the gender question can be skipped.
  if (!canEditRoster()) return "";
  return `
    <span class="mini-gender">
      <button type="button" class="${m.gender === "male" ? "on" : ""}" onclick="setGender(${m.id}, 'male')">男</button>
      <button type="button" class="${m.gender === "female" ? "on" : ""}" onclick="setGender(${m.id}, 'female')">女</button>
    </span>
  `;
}

/** Flips the toggle first and sends afterwards, so it feels like a switch.
 */
async function setGender(playerId, gender) {
  if (!canEditRoster()) return;
  const member = (currentSeason.members || []).find((m) => m.id === playerId);
  const previous = member ? member.gender : null;
  // Already set: nothing to draw or send.
  if (previous === gender) return;
  if (member) member.gender = gender;
  bumpLocalRevision();
  renderMembers(currentSeason);
  try {
    await postJson(API_BASE, `/players/${playerId}/gender`, { gender }, "PUT");
    renderRosterLists();
  } catch (e) {
    if (member) member.gender = previous;
    bumpLocalRevision();
    renderRosterLists();
    toast(`設定性別失敗：${e.message}`);
  }
}

/** Links a LINE account to the roster entry typed in for that person
 * earlier. The server never guesses this by name, so the organizer
 * decides.
 */
async function linkToRosterEntry(linePlayerId) {
  const guests = (currentSeason.members || []).filter((m) => !m.linked);
  if (guests.length === 0) {
    toast("本季名單上沒有標示訪客的人可以對應。");
    return;
  }
  const options = guests.map((m, i) => `${i + 1}. ${m.name}`).join("\n");
  const choice = prompt(`這個 LINE 帳號其實是名單上的誰？輸入編號：\n\n${options}`);
  if (!choice) return;
  const picked = guests[Number(choice) - 1];
  if (!picked) {
    toast("沒有這個編號");
    return;
  }
  if (
    !confirm(`確定「${picked.name}」就是這個 LINE 帳號嗎？

合併後這個人的帳務紀錄會保留，之後他就能自己請假和報名。`)
  ) {
    return;
  }
  try {
    await postJson(API_BASE, `/clubs/${currentClubId()}/players/${picked.id}/link`, {
      line_player_id: linePlayerId,
    });
    reloadCurrentPage();
  } catch (e) {
    toast(`合併失敗：${e.message}`);
  }
}

async function removeFromClub(playerId) {
  const member = currentPool.find((person) => person.id === playerId);
  if (!member || !canEditRoster() || rosterWrites.has(playerId)) return;
  const name = member.name;
  if (
    !confirm(`要把「${name}」移出球隊嗎？

他們之後可以再用邀請連結加入。`)
  )
    return;
  rosterWrites.add(playerId);
  currentPool = currentPool.filter((person) => person.id !== playerId);
  allClubMembers = allClubMembers.filter((person) => person.id !== playerId);
  bumpLocalRevision();
  renderRosterLists();
  try {
    await enqueueRequest(() =>
      deleteJson(API_BASE, `/clubs/${currentClubId()}/members/${playerId}`)
    );
    rosterWrites.delete(playerId);
    renderRosterLists();
    toast(`已將 ${name} 移出球隊`, "good");
  } catch (e) {
    if (!currentPool.some((person) => person.id === playerId))
      currentPool = [...currentPool, member];
    if (!allClubMembers.some((person) => person.id === playerId))
      allClubMembers = [...allClubMembers, member];
    rosterWrites.delete(playerId);
    bumpLocalRevision();
    renderRosterLists(playerId);
    toast(`移出球隊失敗：${e.message}`);
  }
}

function canEditRoster() {
  return (
    !!currentSeason &&
    currentSeason.settled_at === null &&
    (!seasonHasStarted(currentSeason) || rosterEditing)
  );
}

function renderMembers(season) {
  const settled = season.settled_at !== null;
  const started = seasonHasStarted(season);
  const editButton = document.getElementById("roster-edit");
  document.getElementById("settled-note").hidden = !settled;
  editButton.hidden = settled || !started;
  editButton.setAttribute("aria-pressed", String(rosterEditing));
  editButton.textContent = rosterEditing ? "完成" : "✎ 更正名單";
  document.getElementById("warn-note").hidden = !started || !rosterEditing || settled;
  document.getElementById("roster-hint").textContent =
    "本季固定成員依整季計費；單場是否參加請在場次中設定。";
  document.getElementById("roster-count").textContent = `${season.members.length} 人`;

  const list = document.getElementById("member-list");
  if (season.members.length === 0) {
    list.innerHTML = '<div class="empty">尚無固定成員</div>';
    return;
  }
  list.innerHTML = season.members
    .map((member) => {
      const actions = rosterWrites.has(member.id)
        ? '<span class="roster-write-state"><i class="spinner sm" aria-label="儲存中"></i></span>'
        : `${genderButtons(member)}
             ${canEditRoster() ? `<button type="button" class="icon-btn remove" title="從本季固定名單移除" aria-label="從本季固定名單移除 ${escapeHtml(member.name)}" onclick="removeMember(${member.id})">−</button>` : ""}`;
      return `
        <div class="member-row${movingPlayerId === member.id ? " roster-row-entering" : ""}" data-player-id="${member.id}">
          <span class="pool-who">
            ${avatarHtml(member.name, member.avatar_url)}
            <span>${escapeHtml(member.name)}${genderTag(member.gender)}${guestTag(member)}</span>
          </span>
          <span class="row-actions">
            ${actions}
          </span>
        </div>
      `;
    })
    .join("");
}

document.getElementById("roster-edit").addEventListener("click", () => {
  rosterEditing = !rosterEditing;
  if (rosterEditing) setPoolExpanded(true);
  else setPoolExpanded(false);
  renderMembers(currentSeason);
  renderJoinPool();
});

function openGuestDialog() {
  if (!canEditRoster()) return;
  const input = document.getElementById("new-member-name");
  input.value = "";
  document.getElementById("new-member-gender").value = "";
  document.getElementById("guest-backdrop").hidden = false;
  input.focus();
}

function closeGuestDialog() {
  document.getElementById("guest-backdrop").hidden = true;
}

document.getElementById("guest-backdrop").addEventListener("click", (event) => {
  if (event.target === event.currentTarget) closeGuestDialog();
});

async function addGuest() {
  if (!canEditRoster()) return;
  const input = document.getElementById("new-member-name");
  const genderInput = document.getElementById("new-member-gender");
  const name = input.value.trim();
  // Checked here so an empty name gets a message.
  if (!name) {
    toast("請先輸入訪客的名字");
    input.focus();
    return;
  }
  try {
    const added = await postJson(API_BASE, `/clubs/${currentClubId()}/guests`, {
      name,
      gender: genderInput.value || null,
    });
    input.value = "";
    genderInput.value = "";
    closeGuestDialog();
    addGuestToPoolLocally(added);
    toast(`已將 ${added.name} 加入其他成員`, "good");
  } catch (e) {
    toast(`新增訪客失敗：${e.message}`);
  }
}

async function removeMember(playerId) {
  const member = currentSeason.members.find((m) => m.id === playerId);
  if (!member || !canEditRoster() || rosterWrites.has(playerId)) return;
  if (
    seasonHasStarted(currentSeason) &&
    !confirm(`將「${member.name}」自本季固定名單移除後，將沖銷其本季季費。確定要更正嗎？`)
  ) {
    return;
  }
  rosterWrites.add(playerId);
  returnToPoolLocally(member);
  bumpLocalRevision();
  try {
    await enqueueRequest(() =>
      deleteJson(API_BASE, `/seasons/${currentSeason.id}/members/${playerId}`)
    );
    rosterWrites.delete(playerId);
    renderRosterLists();
    toast(`已將 ${member.name} 移回其他成員`, "good");
  } catch (e) {
    currentPool = currentPool.filter((person) => person.id !== playerId);
    if (!currentSeason.members.some((person) => person.id === playerId)) {
      currentSeason.members = [...currentSeason.members, member];
    }
    rosterWrites.delete(playerId);
    bumpLocalRevision();
    renderRosterLists(playerId);
    toast(`移除失敗：${e.message}`);
  }
}
