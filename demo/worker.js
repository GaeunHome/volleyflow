// The backend: the project's own Python package, run by Pyodide. In a
// worker, so the page stays responsive while it starts.

import { loadPyodide } from "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/pyodide.mjs";

const CLUB_NAME = "示範球隊";

const started = (async () => {
  postMessage({ stage: "python" });
  const source = fetch("backend.zip").then((response) => {
    if (!response.ok) throw new Error(`backend.zip: ${response.status}`);
    return response.arrayBuffer();
  });
  const python = await loadPyodide({
    packages: ["fastapi", "sqlalchemy", "httpx", "pydantic"],
    stdout: () => {},
  });
  postMessage({ stage: "backend" });
  python.unpackArchive(await source, "zip");
  const server = python.pyimport("server");
  postMessage({ stage: "club" });
  server.seed(CLUB_NAME);
  postMessage({ stage: "ready" });
  return { python, server };
})();
started.catch((error) => {
  console.error(error);
  postMessage({ failed: true });
});

function answer({ python, server }, message) {
  if (message.kind === "reset") {
    server.reset();
    return null;
  }
  const headers = python.toPy(message.headers);
  const result = server.handle(message.method, message.url, headers, message.body);
  const [status, type, text] = result.toJs();
  result.destroy();
  headers.destroy();
  return { status, type, text };
}

self.addEventListener("message", async ({ data }) => {
  try {
    postMessage({ id: data.id, answer: answer(await started, data) });
  } catch (error) {
    console.error(error);
    postMessage({ id: data.id, error: "the demo's backend failed" });
  }
});
