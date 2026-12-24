// Starts one Chromium browser server for a confined Grenslan browser worker
// (RETRIEVAL-VALIDATION §5.1), using Playwright's documented
// chromium.launchServer(). Run by Playwright's bundled Node inside the
// worker's namespaces, with PLAYWRIGHT_DRIVER_PACKAGE naming the driver package.
//
// The launch options arrive as one JSON object on standard input, so the
// WebSocket path among them appears in no command line or environment. They
// are fixed by the worker that starts this script; a connecting client cannot
// change them. Without "chromiumSandbox": true nothing is launched (exit 64).
//
// On success it prints one line, {"port": N}, the port the server listens on.
// On a launch failure it prints {"error": "..."} and exits 65; the error is
// Playwright's first line followed by the FATAL, then the ERROR, lines the
// browser wrote to standard error. Chromium's "No usable sandbox!" is FATAL in
// Chrome for Testing and ERROR in Debian's build. SIGTERM and SIGINT close the
// server and exit.
'use strict';

const fs = require('fs');

function fail(status, message) {
  console.log(JSON.stringify({ error: message }));
  process.exit(status);
}

// At most this many of the browser's FATAL and ERROR lines, each cut to this length, are reported.
const LOG_LINES = 4;
const LOG_LENGTH = 500;

// Playwright's first line, then the browser's own FATAL and ERROR lines from the log Playwright appends.
function launchError(error) {
  const lines = String(error.message).split('\n');
  const level = (name) => lines.filter((line) => line.includes(`:${name}:`));
  const reported = [...level('FATAL'), ...level('ERROR')]
    .slice(0, LOG_LINES)
    .map((line) => line.replace(/^\[pid=\d+\]\[err\] /, '').slice(0, LOG_LENGTH));
  return [lines[0], ...reported].join(' ');
}

let options;
try {
  options = JSON.parse(fs.readFileSync(0, 'utf8'));
} catch (error) {
  fail(64, `the launch options are not valid JSON: ${String(error.message).split('\n')[0]}`);
}
if (options === null || typeof options !== 'object' || options.chromiumSandbox !== true) {
  console.error('refusing to launch without chromiumSandbox: true');
  process.exit(64);
}

// Until the server is up, a signal ends the process normally, so Playwright's
// exit handler still kills a browser it has already started.
const early = () => process.exit(0);
process.on('SIGTERM', early);
process.on('SIGINT', early);

(async () => {
  let server;
  try {
    const { chromium } = require(process.env.PLAYWRIGHT_DRIVER_PACKAGE);
    server = await chromium.launchServer(options);
  } catch (error) {
    fail(65, launchError(error));
  }
  const port = Number(new URL(server.wsEndpoint()).port);
  console.log(JSON.stringify({ port }));
  let closing = false;
  const stop = async () => {
    if (closing) return;
    closing = true;
    try {
      await server.close();
    } finally {
      process.exit(0);
    }
  };
  process.off('SIGTERM', early);
  process.off('SIGINT', early);
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
})();
