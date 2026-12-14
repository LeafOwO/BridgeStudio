# 构建、测试与发行

源码白名单由 `tools/source_release.py` 的 `GROUPS` 和 `PLUGINS` 固定。此版本源码归档包含卸载器实现、构建器和维护夹具；源码归档不含运行时或编译二进制。

在源码根目录设置路径变量，再执行构建：

```powershell
$py = '.\.venv\Scripts\python.exe'
$sourceZip = Join-Path $PWD 'BridgeStudio-v0.14.0-source.zip'
$portableZip = Join-Path $PWD 'BridgeStudio-v0.14.0-win64.zip'
$pythonHome = Join-Path $PWD 'runtime-python'
$packages = Join-Path $pythonHome 'packages'
$sdk = Join-Path $PWD 'webview2-sdk'
$portableRoot = Join-Path $PWD 'portable-win'
$scratch = Join-Path $PWD 'maintenance-scratch'

& $py -I -B -X utf8 tools/source_release.py --check
& $py -I -B -X utf8 tests/run_release.py
& $py -I -B -X utf8 tools/source_release.py --out $sourceZip
& $py -I -B -X utf8 tools/portable.py --python-home $pythonHome --packages $packages --webview-sdk $sdk --out $portableZip
& $py -I -B -X utf8 tools/verify_release.py $sourceZip $portableZip
& $py -I -B -X utf8 tests/maintenance_smoke.py $portableRoot $scratch
Get-FileHash -Algorithm SHA256 -Path $sourceZip,$portableZip
```

便携构建器会编译根级卸载器，把它与外部 `MANIFEST.json` 的自绑定模板一起写入包。校验器检查源码 336 文件、便携 manifest 1108 文件、卸载器身份占位和包成员；不要手工改清单或替换卸载器。源码和便携包都要解压到新目录逐文件核验。

验收必须包括 standard、windows-full、维护夹具、归档 CRC、manifest、摘要、链接、敏感扫描和源码重建。维护夹具不使用真实数据、真实服务或固定生产端口。
