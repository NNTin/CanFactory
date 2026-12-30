# Shared camera profiles

`cfcal intrinsics save --shared` writes a profile here; `cfcal intrinsics list` and `apply` look here after the local
store. **Profiles are local by default** (`$CFCAL_PROFILE_DIR`, else `~/.config/canfactory/calibration/profiles`), so this
folder is empty unless the owner decides to share a camera's profile in the repository (#188). Commit one only then.

A profile is a calibration session with one camera (`source: "profile"`) and its fingerprint under
`extensions["cfcal.profile"]`: see [../README.md](../README.md#cfcal-intrinsics) and the skill
`.claude/skills/camera-calibration/SKILL.md`. It holds for one device, lens, zoom, focus, orientation and resolution.
