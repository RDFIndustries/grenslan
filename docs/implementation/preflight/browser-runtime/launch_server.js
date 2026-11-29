// Disposable spike launcher (not Grenslan service code): starts one Chromium
// browser server with Playwright's documented chromium.launchServer() and
// prints its WebSocket endpoint as one JSON line. The options, which include
// the secret WebSocket path, are read as JSON from standard input, so they never
// appear in a command line; they never come from the connecting client.
// Stops on SIGTERM.
//
// Usage: node launch_server.js < options.json
const path = require('path');
const driver = path.join(process.env.PLAYWRIGHT_DRIVER_PACKAGE);
const { chromium } = require(driver);

(async () => {
  const options = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  if (options.chromiumSandbox !== true) {
    console.error('refusing to launch without chromiumSandbox: true');
    process.exit(64);
  }
  let server;
  try {
    server = await chromium.launchServer(options);
  } catch (error) {
    console.log(JSON.stringify({ error: String(error.message).split('\n')[0] }));
    process.exit(65);
  }
  console.log(JSON.stringify({ wsEndpoint: server.wsEndpoint(), pid: server.process().pid }));
  const stop = async () => { await server.close(); process.exit(0); };
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
})();
