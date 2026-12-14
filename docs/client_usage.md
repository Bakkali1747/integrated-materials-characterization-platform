# Windows 独立客户端

当前安装包为 v0.32.0。默认使用日常模式，点击左侧类型可展开导航。XRD 的“单样品分析”可直接读取 Profile Data Ascii Dump TXT，支持 SNIP 自动背景扣除和内置 COD 无机物相库匹配（88,311 相，CC-BY-4.0）。“单相精修”和“仪器峰形标定”可调用本机 GSAS-II。

## 安装和启动

双击 `MaterialsCharacterizationPlatform-Setup-0.32.0-win64.exe`，按安装向导安装到当前用户目录。启动客户端无需另装 Python、Git 或申请管理员权限。安装后从桌面快捷方式或开始菜单打开“综合材料表征分析平台”。

目标为 Windows 10（1809 或更高）/Windows 11 x64。界面为中文，安装向导按钮使用英文。客户端未做商业代码签名，Windows 可能显示“未知发布者”；请只使用随交付提供哈希的安装文件。

## 启用 GSAS-II 单相精修与仪器峰形标定

这两项功能依赖本机单独安装的 GSAS-II。在“XRD 分析”下打开任一页面，选择 GSAS-II 环境自带的 `python.exe` 和源码目录。两个页面共用这两项设置。也可以在启动客户端前设置 `GSASII_PYTHON` 和 `GSASII_DIR` 预填路径。请使用可信的本地安装。未配置 GSAS-II 时仍可正常使用峰分析和 COD 匹配。

- **[仪器峰形标定](xrd.md#仪器峰形标定)** 需要标准粉末的原始计数谱、标样单相 `.cif` 及符合采集条件的初始 `.instprm` 或 `.prm`。请先核实标样和仪器条件。`trial_` 文件仅供试算。
- 在标定页选中计算成功的方案，点击“[逐峰复核](xrd.md#逐峰复核)”切换局部峰图。选中已导出仪器参数的方案，点击“[样品适用性](xrd.md#样品适用性)”多选待测原始谱。对照表同时显示标样范围的覆盖情况与采集条件差异。点击“打开结果目录”查看文件。
- **[单相精修](xrd.md#gsas-ii-单相精修)** 需要样品原始谱、样品单相 `.cif` 和匹配的仪器参数文件。可直接选择已有文件，或从标定页面带入候选文件。校准勾选状态不会随文件传递。

## 数据保存

- 默认分析输出：`%LOCALAPPDATA%\IntegratedMaterialsCharacterizationPlatform\output`
- 项目工作区：`%LOCALAPPDATA%\IntegratedMaterialsCharacterizationPlatform\workspace`
- 日志：`%LOCALAPPDATA%\IntegratedMaterialsCharacterizationPlatform\logs\app.log`
- 默认设置：`%LOCALAPPDATA%\IntegratedMaterialsCharacterizationPlatform\settings\gui.json`；升级和卸载保留用户数据目录。
- 用户可以在单样品页面选择其他输出目录。
- 每次分析独立建目录，仍记录原文件哈希、参数、软件版本、构建提交及验证状态。
- 在 Windows“已安装的应用”中卸载程序；卸载不删除上述科研结果和日志。

安装版与源码版复用同一个计算核心。MEMP 的虚部定义与商业软件对照仍待验证，SDAT 仍为候选字段映射；打包不会改变验证状态。现有功能见 `gui_usage.md`。

## 开发构建

使用项目内隔离的 Python 3.12 环境 `output/package-env`，安装 `packaging/requirements-build.txt` 固定版本依赖，再运行：

```powershell
.\output\package-env\Scripts\python.exe packaging/build_client.py
```

构建脚本生成 `output/packaging/build_info.json`，随后构建 `output/dist/IntegratedMaterialsCharacterizationPlatform`，最后用 `output/packaging-tools/InnoSetup/ISCC.exe` 生成 `output/releases` 中的安装包。发布构建必须在干净提交上运行；开发构建会准确标记 dirty。

构建脚本清理 PyInstaller 缓存并隔离 PATH，不从外部开发工具中收集同名运行库。Qt 使用 Windows 系统 ICU，禁止捆绑 Poppler 的不兼容版本。

安装包包含 Python 和动态 Qt 依赖及其 distribution 元数据/许可证。不包含用户真实测量文件，仅含合成验收样品。发布产物不纳入 Git。

冻结版自检（开发验收使用，普通用户无需输入）：

```powershell
IntegratedMaterialsCharacterizationPlatform.exe --self-test "验收输出目录"
```

在输出目录之后依次追加标样谱、标样 CIF、初始仪器参数三个文件路径，可验收 GSAS-II 试算、逐峰复核与单相精修回读。再追加一份或多份样品谱路径，可验收样品适用性对照。请使用独立的验收目录，生成的记录包含所选数据和本机路径。

自检经过真实 Qt 导入和分析按钮、后台任务、四类嵌入图、Excel 导入和四种图片导出，输出 `smoke_report.json`。仍需在其他独立 Windows 电脑上确认兼容性；同机隔离 PATH 验收不等于跨机器实测。

## v0.9.4 操作优化

使用说明见 [optimizations.md](optimizations.md)。默认完整导出保持不变；快速预览为可选模式。参考对照不自动更改科研验证状态。
