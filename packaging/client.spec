# PyInstaller：只收集 GUI 所用依赖，Qt 使用动态库，保留第三方许可。
from pathlib import Path
import os
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

root = Path(SPECPATH).parent
datas = [(str(root / 'output/packaging/build_info.json'), '.'),
         (str(root / 'core/gsas_worker.py'), 'core'),
         (str(root / 'core/gsas_calibration.py'), 'core'),
         (str(root / 'sample_data/synthetic_constant.csv'), 'sample_data'),
         (str(root / 'sample_data/synthetic_legacy.xls'), 'sample_data'),
         (str(root / 'assets/app.png'), 'assets'),
         (str(root / 'assets/cod_inorg_compact.zip'), 'assets'),
         (str(root / 'assets/COD_LICENSE.txt'), 'assets'),
         (str(root / 'docs/client_usage.md'), 'docs')]
datas += [(str(root / 'docs/gui_phase2.md'), 'docs')]
datas += [(str(root / 'docs/gui_phase3.md'), 'docs')]
datas += [(str(root / 'docs/gui_phase4.md'), 'docs')]
datas += [(str(root / 'docs/multi_thickness_rl.md'), 'docs')]
datas += [(str(root / 'docs/origin_data.md'), 'docs')]
datas += [(str(root / 'docs/optimizations.md'), 'docs')]
datas += [(str(root / 'docs/report.md'), 'docs')]
datas += [(str(root / 'docs/sparameters.md'), 'docs')]
datas += [(str(root / 'docs/workspace.md'), 'docs')]
datas += [(str(root / 'docs/xrd.md'), 'docs')]
datas += collect_data_files('docx')
datas += collect_data_files('reportlab')
for package in ('numpy', 'pandas', 'matplotlib', 'openpyxl', 'xlrd', 'PySide6', 'PySide6_Essentials',
                'PySide6_Addons', 'shiboken6', 'pillow', 'python-docx', 'reportlab'):
    datas += copy_metadata(package)

a = Analysis([str(root / 'run_gui.py')], pathex=[str(root)], binaries=[], datas=datas,
             hiddenimports=['matplotlib.backends.backend_qtagg', 'openpyxl', 'xlrd', 'export.report',
                            'docx', 'reportlab.pdfbase._cidfontdata'],
             hookspath=[], runtime_hooks=[],
             excludes=['pytest', 'pytestqt', 'tkinter', 'IPython', 'scipy', 'PyQt5', 'PyQt6'],
             hooksconfig={'matplotlib': {'backends': ['Agg', 'QtAgg', 'pdf', 'svg']}})
# Windows 10+ 提供 Qt 所需的非版本化 ICU API；不能带入 Poppler 的同名版本化 ICU。
a.binaries = [entry for entry in a.binaries if Path(entry[0]).name.lower() not in ('icuuc.dll', 'icuin.dll') and not Path(entry[0]).name.lower().startswith('icudt')]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='IntegratedMaterialsCharacterizationPlatform',
          debug=False, strip=False, upx=False, console=bool(os.environ.get('CLIENT_DEBUG_CONSOLE')),
          icon=str(root / 'assets/app.ico'))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='IntegratedMaterialsCharacterizationPlatform')
