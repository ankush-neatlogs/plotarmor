// `node mock/server.ts [port]`: the production build, which is a part of the Python package, with the example API beside it. The
// browser tests use it, with the same content security policy as the service.
import { existsSync, readFileSync, statSync } from "node:fs";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
import { answer } from "./api.ts";

const DIST = fileURLToPath(new URL("../../src/plotarmor/webapp", import.meta.url));
const TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2",
};

export function serveApi(request: IncomingMessage, response: ServerResponse) {
  const { status, body } = answer(request.method ?? "GET", new URL(request.url ?? "/", "http://mock"));
  response.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" }).end(JSON.stringify(body));
}

function serveFile(request: IncomingMessage, response: ServerResponse) {
  const path = normalize(decodeURIComponent(new URL(request.url ?? "/", "http://mock").pathname));
  const file = join(DIST, path);
  const found = file.startsWith(DIST) && existsSync(file) && statSync(file).isFile();
  const send = found ? file : join(DIST, "index.html"); // every other address is a page of the app
  response.writeHead(200, {
    "Content-Type": TYPES[extname(send)] ?? "application/octet-stream",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
  }).end(readFileSync(send));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const server = createServer((request, response) =>
    request.url?.startsWith("/v1/") ? serveApi(request, response) : serveFile(request, response));
  server.listen(Number(process.argv[2] ?? 0), "127.0.0.1", () => {
    console.log(`PlotArmor with made-up records: http://127.0.0.1:${(server.address() as AddressInfo).port}/`);
  });
}
