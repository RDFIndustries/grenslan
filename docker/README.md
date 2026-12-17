# Grenslan foundation container

The development and reference image runs Grenslan's service with bundled SearXNG as a separately supervised, namespace-confined process (AD-423, `docs/implementation/SEARXNG-EGRESS.md`). Full release packaging is PRP-006 work. This image is the foundation path: it can be built from the repository and run locally.

| File | Purpose |
|---|---|
| `Dockerfile` | The image recipe. The base and uv images are pinned by digest. Python dependencies are installed from hash-verified locks, and the browser's Debian packages at the versions `packaging/debian/packages.lock` pins. Grenslan distributes this recipe, not a built image (below, "Source and notices"). |
| `seccomp.json` | Grenslan's seccomp profile: Docker's default, plus the namespace and mount rules that SearXNG's confinement, browser workers and their private roots need. |
| `seccomp-docker-default.json` | Docker's default profile (moby/profiles `seccomp/v0.2.3`, Apache-2.0), which `seccomp.json` is derived from. |
| `seccomp.py` | Regenerates `seccomp.json`. Run with `--check` to verify it is current, or with `--variant no-browser-sandbox --output PATH` to write the test-only variant. |
| `grenslan.apparmor` | Grenslan's AppArmor profile, for hosts that enforce AppArmor. Shipped and **unverified** (below). |
| `apparmor-template.go` | Docker's default AppArmor template (moby/profiles `apparmor/v0.2.2`, Apache-2.0), vendored unchanged; `grenslan.apparmor` is derived from it. |
| `apparmor.py` | Regenerates `grenslan.apparmor`, refusing a template whose SHA-256 has changed. Run with `--check` to verify it is current (`scripts/check.sh` does). |
| `Dockerfile.browser-test` | Local images built on the release image: the `local` stage may add alternative browsers for evaluation (below, "Alternative browsers"); the default `test` stage adds the test packages for `scripts/browser-gates.sh`. Neither is to be published. |
| `NOTICE.md` | Installed as `/usr/share/doc/grenslan/NOTICE.md`, with all third-party notices. |
| `smoke-test.sh` | Isolation smoke test for a built image. |
| `certificate-restart-test.sh` | Replaces the mounted certificate and restarts the container, without rebuilding the image. |
| `container-replacement-test.sh` | Replaces the container with a new one from the same image and mounted configuration, and checks that it serves the same credential and capabilities and keeps none of the old container's state. |
| `offline-install-test.sh` | Installs both environments with no network, from a hash-verified wheelhouse and a local SearXNG mirror. |

## Build

From the repository root:

```sh
docker build -f docker/Dockerfile -t grenslan:dev .
```

The build fetches SearXNG's pinned source, the hash-locked Python packages (with the `layout` extra: Docling, CPU PyTorch from PyTorch's index, and Tesseract through `tesserocr`), Debian's `chromium-headless-shell` with its runtime packages, Tesseract's English and script-detection data, and the layout and table-structure models, about 385 MB, from the commits `src/grenslan/extraction/layout_models.json` pins. It fails if the committed notices (`packaging/notices/`) no longer match the packages it installed (its `notices.py check` step), if the installed Debian packages differ from `packaging/debian/packages.lock` or lack their copyright files, if the browser executable's SHA-256 is not the one `src/grenslan/browser/browser.manifest.json` pins, or if a model file's SHA-256 or size is not the pinned one. The running image downloads nothing.

Tesseract reads English by default. To add other languages, name their Debian language codes (the suffix of Debian's `tesseract-ocr-<code>` packages, for example `deu`, `fra` or `chi_sim`):

```sh
docker build -f docker/Dockerfile --build-arg TESSERACT_LANGUAGES="deu fra" -t grenslan:dev .
```

Each is installed at the same Debian version as the English data; the build fails on a code that is not a Debian package name, or if anything other than the named packages would be installed. Their source is in Debian's `tesseract-lang` package, which `packaging/debian/sources.lock` already pins.

Debian replaces the pinned packages when it publishes a security update, and the build then fails until the pins are updated: the version in `docker/Dockerfile`, the hash in the browser manifest and the two locks, which `packaging/debian/lock.py` regenerates (`docs/implementation/DEPENDENCIES.md`, "Browser").

## Run

```sh
docker run -d --name grenslan \
  --read-only --tmpfs /tmp:rw,nosuid,nodev,size=64m \
  --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp=docker/seccomp.json \
  -v /path/to/config:/etc/grenslan:ro \
  -v /path/to/tls:/run/secrets:ro \
  -p 127.0.0.1:8443:8443 \
  grenslan:dev
```

Notes:
- **Configuration:** `/etc/grenslan/service.yaml` and `/etc/grenslan/providers.yaml`. See `examples/` and `docs/implementation/SERVICE-CONFIGURATION.md`.
- **TLS material:** the certificate and key are at the paths the service configuration names. The examples use `/run/secrets/`.
- **User:** the image runs as uid and gid 10001. Mounted files must be readable by that user.
- **Ports:** publish 8443 only where consumers should reach it. Nothing else listens: SearXNG and its egress proxy use owner-only Unix sockets in a private directory under `/tmp`.
- **Docker socket:** do not mount it, or any other host control interface.
- **Platforms:** the image and the seccomp profile target Linux x86-64 and arm64. Both are validated only on Docker Engine 29.8.2 on WSL2, x86-64; arm64, rootless Docker and AppArmor hosts are untested.
- **Temporary space:** the artifact store and each browser session's downloads live under `/tmp`. The 64 MiB tmpfs above suits search and small retrievals only. With a browser provider that keeps downloads, mount `/tmp` on disk (a volume) or size the tmpfs for the downloads as well as for `cache.max_artifact_bytes`; a kept download is briefly held twice. See `docs/implementation/SERVICE-CONFIGURATION.md` §7c-1.

### Why the seccomp profile is needed

Grenslan starts SearXNG in a new user and network namespace that contains only loopback. Its only way out is Grenslan's egress proxy, which enforces the configured destinations. Docker's default seccomp profile allows creating namespaces only with `CAP_SYS_ADMIN`.

`seccomp.json` is Docker's default plus these rules (the explanation of each is in `seccomp.py`):
- `unshare` with flags exactly `CLONE_NEWUSER | CLONE_NEWNET`, for SearXNG's confinement.
- `unshare` with flags exactly `CLONE_NEWUSER | CLONE_NEWNET | CLONE_NEWNS | CLONE_NEWPID`, and `mount`, `umount2` and `pivot_root`, for the private root and PID namespace that the worker launcher (`grenslan.workers.confine --private-root`) gives browser workers. The PID namespace lets the private root mount a fresh `/proc` that lists only the worker's own processes, with the paths Docker masks in a container's `/proc` masked again, and when its first process dies the kernel ends every process in it.
- `clone` with flags exactly `CLONE_NEWUSER | SIGCHLD`, `CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET | SIGCHLD` or `CLONE_NEWPID | SIGCHLD`, `unshare` with exactly `CLONE_NEWUSER`, and `chroot`, for Chromium's own sandbox (measured in RETRIEVAL-VALIDATION.md §5.3).

Every other flag combination is still refused, including either flag alone or with extra namespaces. The `clone` rules compare argument 0, where x86-64 and arm64 pass the flags; on s390 and s390x the flags are argument 1, so the rules never match there and Chromium's sandbox fails closed. `mount`, `umount2`, `pivot_root` and `chroot` take pointer arguments, which seccomp cannot filter, so they are allowed unconditionally. The kernel still refuses them to a process without `CAP_SYS_ADMIN` (`CAP_SYS_CHROOT` for `chroot`) in the user namespace that owns its mount namespace, so in the container's own namespaces they remain refused. They work only inside a user namespace the process created itself.

The profile allows these calls for every process in the container, not only workers. That is a wider kernel surface than Docker's default, accepted so that workers can have a private root. The container still needs no added capability and stays non-root.

`seccomp.py --variant no-browser-sandbox` writes the same profile without Chromium's sandbox rules: Docker's default plus only the two `unshare` rules and `mount`, `umount2` and `pivot_root`. It is never deployed. `scripts/browser-gates.sh` generates it at run time to show that a browser worker that cannot build Chromium's sandbox fails closed while the launcher itself still starts.

On kernels other than the validation host's (WSL2 5.15), mounting the worker's fresh `/proc` under Docker's `/proc` masks may be refused. The worker then fails closed; it has not been tried elsewhere.

Without the profile, Grenslan still starts, but bundled SearXNG is `unavailable`. It never runs unconfined. The log says why:

```
provider searxng_bundled: initializing -> unavailable (provider_unavailable: SearXNG cannot be confined on this host: ... Operation not permitted. In a container, run it with Grenslan's seccomp profile (docker/README.md).)
```

### AppArmor profile (shipped, unverified)

On hosts that enforce AppArmor, Docker applies its `docker-default` profile, which does not permit creating user namespaces where the kernel restricts them (Ubuntu 23.10 and later set `kernel.apparmor_restrict_unprivileged_userns=1`) and denies every `mount`. `grenslan.apparmor` is Grenslan's profile for those hosts: Docker's default container profile (moby/profiles `apparmor/v0.2.2`, vendored unchanged as `apparmor-template.go`), with ABI 4.0, `userns,`, and in place of `deny mount,` only the mounts and `pivot_root` that a worker's private root needs (the list and reasons are in `apparmor.py`). The kernel still refuses those mounts outside a user namespace the process created itself. Load it and run the container with it:

```sh
sudo apparmor_parser -r -W docker/grenslan.apparmor
docker run ... --security-opt apparmor=grenslan ...
```

**It is unverified.** The validation host has no AppArmor. The profile compiles with `apparmor_parser` 4.1.0 (`-Q -K`), but it has never been loaded or enforced, so whether it lets SearXNG, browser workers and Chromium's sandbox start under Ubuntu 23.10 and later is not known (RETRIEVAL-VALIDATION.md §7.8). If it does not, they fail closed. Never run the container with `apparmor=unconfined` to make them start.

Until it is verified, these options remain on such hosts:
- an external SearXNG instance (`examples/`, external mode);
- a host where the restriction is off. Turning it off host-wide is not recommended.

Hosts with `user.max_user_namespaces=0` fail closed the same way.

## Browser

The image includes the browser the browser provider runs: Debian's `chromium-headless-shell`, driven by Playwright, in a confined worker per session. Without a `browser` provider enabled, `web_open` renders, `route: auto` escalations and the browser session tools are unavailable.

### Alternative browsers

The `local` stage of `Dockerfile.browser-test`, built on the release image, can install alternative Chromium-family browsers for evaluation, through two build arguments that are off by default:

```sh
docker build -f docker/Dockerfile -t grenslan:dev .
docker build -f docker/Dockerfile.browser-test --target local \
  --build-arg BASE_IMAGE=grenslan:dev --build-arg INSTALL_CLEARCOTE=1 -t grenslan:local-browser .
```

- `--build-arg INSTALL_CLEARCOTE=1`: Clearcote's open build (151.0.7922.108), downloaded from its GitHub release. The build checks the archive's and the `chrome` executable's SHA-256 against the release's GPG-signed `SHA256SUMS.txt`. It is installed under `/opt/alternative-browsers/clearcote`.
- `--build-arg INSTALL_BRAVE_ORIGIN=1`: Brave Origin (`brave-origin` 1.101.63), from Brave's apt repository. The build checks the repository keyring's and the package's SHA-256. It is installed under `/opt/brave.com/brave-origin`. Brave Origin is free on Linux under Brave's terms, which the operator accepts by choosing to install it.

An operator selects one with the browser provider's `adapter_settings` (SERVICE-CONFIGURATION.md §7c-1a). **Do not publish or distribute an image built with either argument:** its notices do not cover the alternatives, and Grenslan does not redistribute them.

### Running with the browser

Run the image as above, with a larger `/tmp` and shared memory for the browser:

```sh
docker run -d --name grenslan \
  --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --shm-size=256m \
  --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp=docker/seccomp.json \
  -v /path/to/config:/etc/grenslan:ro \
  -v /path/to/tls:/run/secrets:ro \
  -p 127.0.0.1:8443:8443 \
  grenslan:dev
```

- **Seccomp profile:** required. Without it Chromium's sandbox cannot be built and the browser provider is unavailable; it never runs unsandboxed. The AppArmor caveats above apply to browser workers too.
- **Provider configuration:** enable a `browser` provider and add it to `routing.browser`; for direct `web_open` add a `direct-http` retrieval provider to `routing.retrieval`. `examples/providers.yaml` shows the browser provider, its network and disclosure scopes and its profiles (leave `user_agent` unset).
- **Permissions:** a credential needs `web_open`, and `browser_render` for renders (SERVICE-CONFIGURATION.md §7c-2), plus `artifact_get` to read what was captured. The browser session tools need their own permissions.
- **Startup:** the log line `provider browser: initializing -> ready` means the startup probe launched sandboxed Chromium and accepted the profiles. `unavailable` names the reason.
- **Temporary space:** size `/tmp` for the artifact store and every session's downloads (§7c-1 of SERVICE-CONFIGURATION.md).
- **Analytics on a site's own host:** a page stays `partial` while the browser refuses a request to its own site, even when that request is analytics. [`docs/guides/BACKGROUND-WRITE-HOSTS.md`](../docs/guides/BACKGROUND-WRITE-HOSTS.md) tells an agent maintaining the deployment how to judge such a host and add it to `browser.background_write_hosts`.

## Keeping tracker rules current

The image's bundled ClearURLs rules are pinned, so they age. Grenslan never fetches newer rules by itself (SERVICE-CONFIGURATION.md §7b). To keep them current, schedule `grenslan tracker-rules update` from outside the container and send `SIGHUP` after each successful update. The update runs the same validation and outbound enforcement as the service. If it fails, the file stays unchanged and no reload is sent.

### Setup

1. Mount a writable directory for the rules. Mount the directory, not a single file, because the update replaces the file by renaming a temporary file next to it.

   ```sh
   install -d -o 10001 -g 10001 -m 0755 /srv/grenslan/tracker-rules
   ```

   Then add this to the `docker run` command above:

   ```sh
   -v /srv/grenslan/tracker-rules:/var/lib/grenslan/tracker-rules
   ```

2. Fetch the rules once, before setting `tracker_rules_file`. A missing or invalid rules file stops startup.

   ```sh
   docker exec grenslan grenslan tracker-rules update --output /var/lib/grenslan/tracker-rules/rules.json
   ```

3. In `service.yaml`, set:

   ```yaml
   tracker_rules_file: /var/lib/grenslan/tracker-rules/rules.json
   ```

4. Apply it:

   ```sh
   docker kill -s HUP grenslan
   ```

   The log shows `reload: tracker rules in use: operator rules file (SHA-256 …)`, and `capabilities_get` names the same file.

### Scheduling with host cron

ClearURLs changes every one to two weeks, so a weekly run is enough. Put this in `/etc/cron.d/grenslan-tracker-rules`:

```
# Weekly, Monday 04:17. The reload is sent only if the update succeeded.
17 4 * * 1  root  docker exec grenslan grenslan tracker-rules update --output /var/lib/grenslan/tracker-rules/rules.json && docker kill -s HUP grenslan
```

- **The account that runs this:** it needs access to the Docker daemon. That is root, or a member of the `docker` group, which is equivalent to root. Do not give that access to the Grenslan container itself.
- **Output and failures:** cron mails or logs the command's output, depending on the host. A failed update exits nonzero with the reason, for example a digest mismatch, a validation problem or a refused connection. Grenslan keeps the rules it already has.
- **systemd timers:** the same command can run as a oneshot service with a weekly timer.

### Restricted networks

Run the update on a connected machine, with the same image and no configuration:

```sh
mkdir -p out && chown 10001:10001 out
docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges \
  -v "$PWD/out:/out" grenslan:dev tracker-rules update --output /out/rules.json
```

With no service configuration, as here, the update resolves the rules host with the system resolver. When a service configuration is mounted, the update uses its `resolver` section (SERVICE-CONFIGURATION.md D9), and fails if that section or a resolver CA it names cannot be read.

Then copy `out/rules.json` into `/srv/grenslan/tracker-rules/` on the restricted host and send `SIGHUP`. Copy it under a temporary name in that directory and rename it into place, so the service never reads a partial file. The service validates the file again when it loads it.

### Kubernetes CronJob

In Kubernetes, the CronJob runs the update inside a running Grenslan pod with `kubectl exec`, then signals each pod. This assumes:
- the Grenslan Deployment mounts a PersistentVolumeClaim at `/var/lib/grenslan/tracker-rules`, with `securityContext.fsGroup: 10001` so it is writable;
- the pods are labeled `app.kubernetes.io/name: grenslan`, and the container is named `grenslan`;
- the steps in "Setup" were done once (`kubectl exec` instead of `docker exec`).

With more than one replica, the claim must be `ReadWriteMany`, so that every pod reads the same file.

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: grenslan-tracker-rules
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: grenslan-tracker-rules
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list"]
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["create"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: grenslan-tracker-rules
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: grenslan-tracker-rules
subjects:
  - kind: ServiceAccount
    name: grenslan-tracker-rules
---
apiVersion: batch/v1
kind: CronJob
metadata:
  name: grenslan-tracker-rules
spec:
  schedule: "17 4 * * 1"          # weekly, Monday 04:17
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 1
  failedJobsHistoryLimit: 3
  jobTemplate:
    spec:
      backoffLimit: 1
      template:
        spec:
          serviceAccountName: grenslan-tracker-rules
          restartPolicy: Never
          securityContext:
            runAsNonRoot: true
            runAsUser: 65532
            seccompProfile: { type: RuntimeDefault }
          containers:
            - name: update
              # Any image that provides kubectl and sh. Pin it by digest.
              image: registry.example.com/kubectl@sha256:<digest>
              securityContext:
                allowPrivilegeEscalation: false
                readOnlyRootFilesystem: true
                capabilities: { drop: ["ALL"] }
              command: ["/bin/sh", "-ec"]
              args:
                - |
                  pods=$(kubectl get pods -l app.kubernetes.io/name=grenslan \
                    --field-selector=status.phase=Running -o name)
                  [ -n "$pods" ] || { echo "no running Grenslan pod" >&2; exit 1; }
                  first=$(echo "$pods" | head -n 1)
                  kubectl exec "$first" -c grenslan -- \
                    grenslan tracker-rules update --output /var/lib/grenslan/tracker-rules/rules.json
                  for pod in $pods; do
                    kubectl exec "$pod" -c grenslan -- sh -c 'kill -HUP 1'
                  done
```

`pods/exec` lets the job's service account run any command in any pod in the namespace, including Grenslan's, which can read its TLS key and provider secrets. Keep Grenslan in its own namespace so that grant stays narrow. If that grant is unacceptable, an alternative is a CronJob that runs the Grenslan image itself to write the shared claim, followed by `kubectl rollout restart deployment/grenslan`, which needs only `patch` on that Deployment. A restart applies the file too, but it interrupts requests in progress, which `SIGHUP` does not.

## Smoke test

```sh
docker/smoke-test.sh grenslan:dev
```

The test runs the image on a temporary internal Docker network with an untrusted probe container. It uses throwaway TLS material and credentials, and removes everything it creates. It checks:
- the image runs non-root;
- SearXNG fails closed without the profile and is ready with it;
- the probe reaches HTTPS ingress, with verified TLS and authentication required;
- a full TCP port scan finds only 8443;
- the container has no other listener;
- another uid can't reach SearXNG's or the proxy's socket;
- a confined process has only loopback and no route out;
- the egress proxy refuses unlisted hosts, metadata, loopback and Grenslan itself;
- there is no Docker socket;
- `docker stop` shuts down cleanly.

## Certificate replacement test

```sh
docker/certificate-restart-test.sh grenslan:dev
```

The test starts the image with a throwaway certificate A mounted, replaces the mounted files with certificate B from the same CA, and restarts the container. From a probe container on a temporary internal network it checks that the service presents A, then B, both verified against the CA; that the same image served both; and that a client without the CA refuses the certificate.

## Container replacement test

```sh
docker/container-replacement-test.sh grenslan:dev
```

The test shows that persistent configuration lives only in what the operator mounts (T-436). It starts container A as above, with a throwaway CA, certificate and credential, and its configuration and TLS material mounted read-only, and records the capabilities an authenticated probe sees. It then writes a marker into A's temporary space, removes A, and starts a new container B from the same image and the same mounts. From a probe container on a temporary internal network it checks that B authenticates the same credential, reports the same capabilities, still refuses an unknown credential, and has none of A's temporary state. It removes everything it creates.

## Source and notices

Grenslan's license and every third-party notice are in `/usr/share/doc/grenslan/`. `NOTICE.md` there gives the layout. SearXNG's complete source is in `/opt/grenslan/searxng/src`.

Grenslan distributes this recipe, not a built image. An image built from it may be published by whoever builds it, and whoever publishes it conveys every bundled component, the browser's Debian packages included, and must make their source available (see the README's License section and `docs/implementation/DEPENDENCIES.md`, "Source for bundled components"). `packaging/searxng/fetch-sources.sh` assembles SearXNG's, and `packaging/debian/fetch-sources.sh` the Debian packages', each verified against pinned hashes.
