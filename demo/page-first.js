// Runs in each of the app's pages before its own scripts: requests to the
// API go to the backend in the surrounding page, and storage is the demo's.

if (window.parent === window || !window.parent.demo) location.replace("../index.html");

const DEMO_API = "https://demo.invalid";

Object.defineProperty(window, "localStorage", { get: () => window.parent.demo.local });
Object.defineProperty(window, "sessionStorage", { get: () => window.parent.demo.session });

const networkFetch = window.fetch.bind(window);

window.fetch = async (input, options = {}) => {
  const url = String(input);
  if (!url.startsWith(DEMO_API)) return networkFetch(input, options);
  const { status, type, text } = await window.parent.demo.request(
    options.method || "GET",
    url,
    { ...options.headers },
    options.body
  );
  // These statuses may not carry a body, even an empty one.
  const body = [204, 205, 304].includes(status) ? null : text;
  return new Response(body, { status, headers: { "Content-Type": type } });
};
