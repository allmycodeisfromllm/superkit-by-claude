# A137F-super

Root-free kitchen for the SM-A137F (a13ve) `super.img`: unpack, modify, repack f2fs
partitions without the `ro` feature, strip AVB, rebuild LP metadata, package for Odin.
See `docs/DESIGN.md`. Stock firmware lives in `stock/` (not committed).

## Branch `minimal`

The same kitchen as `main`, but it only removes encryption and AVB. Compared with Samsung's
`super.img`, the result has

* two changed files, `vendor/etc/fstab.mt6768` and `vendor/etc/fstab.mt6769t`: no encryption of
  `/data`, and no `avb` flags on the five partitions in super (prism, optics and vbmeta_system keep
  theirs, as on `main`);
* no AVB hashtrees and footers;
* partitions that can be mounted read-write, as on `main`, but with only 10 to 27 MiB free in each.

Root settings and debloat are not applied here. They are in `main`'s `mods.toml`.

### Build

Give this branch its own work directory. `mod` does not undo anything, so a `work/stock` that was
prepared on `main` would still carry all of `main`'s changes. To start over, delete the work
directory first, because `unpack` does not remove extra files.

```bash
python3 -m superkit unpack stock/AP/super.raw work/minimal
python3 -m superkit mod work/minimal mods.toml
python3 -m superkit repack work/minimal out/minimal
python3 -m superkit verify --hash out/minimal/super.img work/minimal
python3 -c "from superkit.odin import disabled_vbmeta; disabled_vbmeta('stock/AP/vbmeta.img', 'out/vbmeta-disabled.img')"
python3 -m superkit pack-twrp out/minimal/super.img out/minimal/twrp --vbmeta out/vbmeta-disabled.img --name minimal
```

`out/vbmeta-disabled.img` is Samsung's vbmeta with verification disabled (flags 3). The zip writes
it together with super, because the partitions no longer carry any AVB data to verify.

### Flash

Install the zip from TWRP. Download mode refuses every modified super.

* Coming from a `main` build, `/data` is already unencrypted. Leave it alone, do not format it.
* Coming from an encrypted `/data`, for example stock, format it in TWRP after flashing. This erases
  everything on the phone.

Every boot of this kitchen's images so far also used a boot image with a patched fstab, see
`docs/DESIGN.md` §8.
