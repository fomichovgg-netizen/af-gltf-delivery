# AF · glTF Delivery

**Will this export travel?** Check a local glTF 2.0 delivery for missing textures, a truncated binary buffer, or an out-of-range buffer view before handing it off. One Python file, standard library only. Nothing is uploaded or downloaded.

## Download · Скачать

[Complete ZIP (including the example and tests)](af-gltf-delivery-recovery-source.zip) · [MIT](LICENSE)

Extract the complete ZIP into a new directory and run the commands below from its `af-gltf-delivery/` folder. This repository page contains the CLI source; the complete archive includes `examples/triangle.gltf`. The [SHA256SUMS](SHA256SUMS) file lists source-file checksums, not the ZIP checksum.

Скачайте полный архив и распакуйте в отдельный каталог. Пример модели и тесты уже внутри.

```sh
python check_delivery.py examples/triangle.gltf
# PASS: 1 buffer(s), 1 view(s), 0 image(s)
python check_delivery.py --json path/to/level.glb
python -m unittest -v test_delivery
```

**Requires Python 3.9+.** Exit 0: delivery checks passed; 1: asset failed; 2: invalid CLI usage. Stops at the first issue. JSON output includes a stable category, location, and reason:

```json
{"ok": false, "code": "VIEW_RANGE", "where": "bufferViews[0]", "reason": "bufferView exceeds declared buffer"}
```

| Checks | Intentional boundaries |
| --- | --- |
| Local buffer/image references, embedded data URIs, declared sizes, core buffer-view ranges | Offline portable bundles only. Remote URLs, parent paths and symlinks that point outside the asset folder are rejected. |
| GLB v2 header, chunk order, boundaries and alignment, BIN padding | Reads JSON up to 32 MiB; seeks over binary chunks. Embedded base64 can use additional memory. External binaries are only inspected for file type and size. |
| Embedded image indices and MIME declaration | Does not decode images, validate accessor layouts, inspect extensions, render a scene, or certify full glTF conformance. |

An external binary may be larger than its declared buffer; a view may **not** borrow those extra bytes. The sample triangle is generated from three anonymous coordinates. No production assets, telemetry, plugins, or rendering engine required. Run against a stationary local export, not a directory being edited concurrently. For full semantic validation, use the [Khronos validator](https://github.com/KhronosGroup/glTF-Validator) and test in your target engine. [Format specification](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html).


For portable handoff, decoded path components are also checked for reserved Windows device names (including COM/LPT names with superscript digits ¹, ² and ³), forbidden characters, and trailing dots/spaces. A literal `#` in a filename is supported when encoded as `%23`; raw query/fragment syntax is still rejected. See [Windows naming rules](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file).

### По-русски

Проверяет, что после переноса экспорта на другой компьютер не потеряются внешние файлы и что указанные в модели диапазоны данных помещаются в буферы. Например, если файл текстуры забыли положить рядом с моделью, проверка укажет на её поле `images[n].uri`. Команды выше одинаковы для Windows, Linux и macOS; в Windows вместо `python` можно использовать `py -3`. Это проверка комплектации, а не визуальная приёмка и не замена полному валидатору glTF. Имена файлов проверяются и на ограничения Windows; символ # в имени допустим в URI как %23, но параметры и фрагменты URI по-прежнему не поддерживаются.

MIT · Original source and synthetic fixture.
