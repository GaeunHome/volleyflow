// The page around the app. It starts the backend in a worker, and lends the
// app's pages (in the frame) three things: a way to ask that backend, the
// person they are signed in as, and storage of their own.

const PEOPLE = {
  member: { name: "林書妤", page: "app/member.html" },
  organizer: { name: "周恆", page: "app/organizer.html" },
};
const STAGES = ["python", "backend", "club", "ready"];

/** localStorage as far as the app uses it, stored keys being the object's
 * own. The real one is shared with the published app on this site.
 */
class DemoStorage {
  getItem(key) {
    return Object.prototype.hasOwnProperty.call(this, key) ? this[key] : null;
  }
  setItem(key, value) {
    this[key] = String(value);
  }
  removeItem(key) {
    delete this[key];
  }
}

const frame = document.getElementById("screen");
const starting = document.getElementById("starting");
const waiting = new Map();
let lastId = 0;
let person = "member";

const backend = new Worker("worker.js", { type: "module" });

function ask(message) {
  lastId += 1;
  const id = lastId;
  return new Promise((resolve, reject) => {
    waiting.set(id, { resolve, reject });
    backend.postMessage({ ...message, id });
  });
}

// What page-first.js and page-last.js reach for from inside the frame.
window.demo = {
  request: (method, url, headers, body) => ask({ kind: "request", method, url, headers, body }),
  personName: () => PEOPLE[person].name,
  local: new DemoStorage(),
  session: new DemoStorage(),
};

function showStage(stage) {
  const reached = STAGES.indexOf(stage);
  for (const item of starting.querySelectorAll("[data-stage]")) {
    const at = STAGES.indexOf(item.dataset.stage);
    item.classList.toggle("done", at < reached);
    item.classList.toggle("now", at === reached);
  }
}

function showFailure() {
  starting.hidden = false;
  frame.hidden = true;
  starting.classList.add("failed");
  document.getElementById("starting-title").textContent = "試用環境無法啟動";
  document.getElementById("starting-note").textContent =
    "可能是網路不穩，或瀏覽器版本過舊。請重新載入，或改用較新的瀏覽器。";
  document.getElementById("retry").hidden = false;
}

/** Signs in as one of the two people, on the page that person starts from. */
function become(who) {
  person = who;
  window.demo.local = new DemoStorage();
  window.demo.session = new DemoStorage();
  for (const button of document.querySelectorAll("[data-person]")) {
    button.setAttribute("aria-pressed", String(button.dataset.person === who));
  }
  for (const tips of document.querySelectorAll("[data-tips]")) {
    tips.hidden = tips.dataset.tips !== who;
  }
  frame.contentWindow.location.replace(PEOPLE[who].page);
}

backend.addEventListener("message", ({ data }) => {
  if (data.stage) {
    showStage(data.stage);
    if (data.stage !== "ready") return;
    starting.hidden = true;
    frame.hidden = false;
    for (const button of document.querySelectorAll("button:disabled")) button.disabled = false;
    become(person);
    return;
  }
  if (data.id === undefined) {
    showFailure();
    return;
  }
  const { resolve, reject } = waiting.get(data.id);
  waiting.delete(data.id);
  if (data.error) reject(new Error(data.error));
  else resolve(data.answer);
});
backend.addEventListener("error", showFailure);

for (const button of document.querySelectorAll("[data-person]")) {
  button.addEventListener("click", () => become(button.dataset.person));
}
document.getElementById("reset").addEventListener("click", async () => {
  await ask({ kind: "reset" });
  become(person);
});
document.getElementById("retry").addEventListener("click", () => location.reload());
showStage("python");
