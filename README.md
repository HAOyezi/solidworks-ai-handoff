# solidworks-ai-handoff

让 AI / 画笔直接操控 SolidWorks 的工具桥，核心是一条强制的**「改完必实测」完成门禁**，以及一个 Shapr3D 风格的笔旁推拉加载项（第一阶段）。

> 背景：CAD 自动化里「操作成功 ≠ 模型正确」。SolidWorks API 会静默失败（例如 `FeatureCut` 方向不对时返回 `None`、不报错、体积不变）。本项目把「完成」的定义从命令返回值改成**新鲜几何实测**：只有 `done` 命令在全部契约检查通过后才允许返回 `completed=true`。

## 组成

| 文件 | 作用 |
|---|---|
| `swapi.py` | Python 桥（`SolidWorks` 类）：草图 / 拉伸 / 切除 / 移动面 / 测量 / 门禁 |
| `swctl.py` | 命令行入口，不写 Python 也能建模与验收 |
| `swgate.py` | 完成门禁：契约绑定 → verify → done，状态文件 `.swgate.json` |
| `pen_worker.py` | 笔旁面板的常驻子进程桥（行分隔 JSON，共享命令锁） |
| `pen_panel.py` / `start_pen_panel.cmd` | 外置笔面板（备用入口） |
| `addin/` | 原生 SolidWorks 加载项（C#）：任务 pane + 笔旁上下文条 + 拖动箭头 |
| `tools.json` | 工具清单（参数 / 返回 / 已验证标记），供 agent 读取 |
| `examples/` | 端到端范例：带孔板 + 契约自校验、装配体体检 |
| `smoke.py` | 一键自检（许可证 → COM → 建模 → 测量 → 存盘 → 导出） |
| `test_swapi.py` / `test_swgate.py` | 离线单元测试（107 项，mock COM） |
| `test_sw_live.py` | live 回归（22 项，需真实 SolidWorks，选择性开启） |

## 环境要求

- Windows + SolidWorks 2025（实测 SP0.0，zh-CN；其他版本未验证），需有效许可证
- Python 3.12 + `pywin32` + `Pillow`
- 进程需 High 完整性级别（Low 无法激活 SolidWorks COM，报 `0x80080005`）
- 编译加载项：.NET Framework 4.x 的 `csc` / `RegAsm`（管理员安装）
- 长度单位一律 mm；COM 内部是米，桥已在边界换算

## 快速开始

```bash
python smoke.py            # 9 项自检
python swctl.py status     # 只读，不会启动 SolidWorks
python swctl.py new-part
python swctl.py sketch-begin --plane top
python swctl.py sketch-rect -15 -10 15 10
python swctl.py sketch-end
python swctl.py extrude 6
python swctl.py contract examples/plate_contract.json
python swctl.py verify
python swctl.py done       # 只有这里可能返回 completed=true
python swctl.py save plate.sldprt
```

## 完成门禁

工作流固定为 **contract → 建模 → verify → done**：

- 建模前把原始需求写成 `SPEC.json` 契约（数值 / 布尔 / 数组，带绝对或相对容差）
- 任何建模、重建、保存、导出都会作废旧验证
- `verify` 重新原生实测并逐条判定 PASS / FAIL / UNVERIFIED
- `done` 要求最近一次 verify 全过、文档与配置未变、新鲜快照（含模型戳）与验证时一致
- 无法测量的必需项 = UNVERIFIED，拒绝完成

门禁只保证「所供清单被实测」，不保证需求本身完备；它也不是对抗直接 COM 调用或篡改状态的安全边界。

## 笔旁推拉（加载项，第一阶段）

```bash
python addin/manage_addin.py build      # 管理员
python addin/manage_addin.py install
```

在零件里选中一个实体平面 → 笔旁出现原生拖动箭头和实时 mm 标签 → 拖动松手即提交一个 MoveFace（附 fresh 实测位移）→ 点数值标签打开触摸键盘改数 → 确定对**同一特征**重编辑 → 点空白处结束会话。侧栏任务 pane 保留为备用。

限制：单实体平面、仅法向等距；键盘算术 / Total 模式 / 半透明预览 / 直径编辑 / 特征树重编辑尚未实现。MoveFace 是原生特征，随 SLDPRT 保存，别的机器不装加载项也能读模型。

## 测试

```bash
python -m unittest test_swapi test_swgate          # 离线，107 项
SW_LIVE_TESTS=1 python -m unittest test_sw_live    # live，需真实 SolidWorks
SW_LIVE_TESTS=1 SW_PEN_ADDIN_TESTS=1 python -m unittest test_sw_live   # 含笔旁 UI
```

live 测试会自建自关临时零件；笔旁 UI 测试用真实鼠标注入驱动加载项（不等于真实笔感）。

## 已知缺口

圆角 / 倒角 / 抽壳 / 孔向导 / 阵列；装配体插入与配合；工程图视图 / 尺寸 / BOM。详见 `tools.json` 的 `known_gaps`。