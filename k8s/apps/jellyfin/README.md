# Jellyfin (M6, ondemand group `media`)

`https://homelab.tailnet.ts.net:8453` -> ClusterIP `10.43.0.63:8096`. `replicas: 0` by default:
`lab up media` starts it, `lab down media` and `lab pause` stop it. Gatus probes it without alerts.

## Direct play only

A 1080p software transcode costs ~6-7 cores; `homelab.slice` allows 200% and k3s has no GPU runtime. Three layers:

1. Pod limits `cpu: 1000m`, `memory: 512Mi`: a transcode that slips through is throttled, never starves the slice.
2. `encoding.xml` (enforced on every start by the `enforce-encoding` initContainer): `HardwareAccelerationType`
   `none`, 1 encoder thread, throttling and segment deletion on, no HEVC/AV1 encoding, no tone mapping.
3. Per user, the actual switch: Dashboard > Users > <user> > Playback: untick "Allow video playback that requires
   transcoding" and "Allow audio playback that requires transcoding" (leave remuxing on; it is cheap). Same thing
   by API, which `lab bootstrap` can run for every user after the first-run wizard:

       (paths relative to the Jellyfin server URL)
       GET  Users                        -> ids
       GET  Users/{id}                   -> .Policy
       POST Users/{id}/Policy            body = that Policy with
            "EnableVideoPlaybackTranscoding": false,
            "EnableAudioPlaybackTranscoding": false,
            "EnablePlaybackRemuxing": true
       header: Authorization: MediaBrowser Token="<admin API key>"   (Dashboard > API Keys)

   Clients that cannot direct-play a file then show an error instead of transcoding: re-encode that file on the
   Mac instead (HandBrake, H.264/AAC MP4 plays everywhere).

## Media location

Media lives in `/srv/lab/jellyfin-media` (created by `admin-setup.sh`, owned by uid 1000), mounted read-only at
`/media` in the pod. Copy files in from the host as the lab user (readable by uid 1000). The config and library DB
stay in `/srv/lab/jellyfin` (SQLite should not live on a slow or flaky disk). The media folder is never backed up
(re-creatable); `/srv/lab/jellyfin` is excluded from restic too (rebuildable by a library scan).

Media may live on a separate disk: mount (or bind-mount) it at `/srv/lab/jellyfin-media`, for example with an fstab
`nofail` entry. The manifest only ever references `/srv/lab/...`, so `tests/static/check-manifests.sh` stays strict.
If the disk is not mounted the directory is empty (or missing, and the `type: Directory` hostPath fails and the pod
stays in `ContainerCreating`).

## First run

1. `lab up media`, open `:8453`, run the wizard (admin user, library folder `/media`).
2. Apply the per-user playback policy above.
3. Dashboard > Networking: leave "Allow remote connections" on (tailscale serve proxies from the host),
   "Known proxies" empty is fine.

## Rollback

Remove `apps/jellyfin` from `k8s/kustomization.yaml`, `kubectl -n lab delete deploy/jellyfin svc/jellyfin`,
`sudo tailscale serve --https=8453 off`. `/srv/lab/jellyfin*` stays unless deleted by hand.
