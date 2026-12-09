# 户型填色 · huxing-tianse

给 AI agent（Hermes / Codex / Claude Code 等）用的技能包：把建筑户型平面 PDF **批量**填成统一风格的彩色平面。

房名靠 OCR 自动分类，材质标准内置，不需要每次重讲规则，也不用开 Photoshop。

## 填色规则（固定）

| 空间 | 材质 |
|---|---|
| 卧室、衣帽间（及连通的阳台/书房） | 暖色木地板 |
| 其余套内：客餐厅、厨房、卫生间、玄关、家政间、酒窖、其他阳台、套内楼梯 | 浅灰石纹 |
| 楼栋公共区：门厅、电梯厅/楼梯间、各类管井、设备用房 | 纯中灰 |
| 露台、错层悬挑平台 | 浅绿色（30% 透明） |
| 墙体、家具、洁具 | 留白（原始图叠加在上，线条一个不动） |

**未确认的区域一律留白，绝不靠猜。** 左右两个单元独立分割、独立填色，不镜像。

## 输入要求

- 推荐：天正/CAD **分层导出的 PDF**，带 OCG 图层（`WALL`、`BALCONY`/`RAIL`/`栏杆`、`CURTWALL`、`WINDOW`、`FURNITURE`、文字层等）。
- 可选：一个闭合的 `参考线` 层，用来框定 OCR 识别范围（多户型拼图会按空白自动切分）。
- 扁平 PDF 也能跑，但置信度低——先 `inspect` 看图层。

## 快速开始

```bash
# 1. 首次：准备运行时（自动创建版本化环境，装齐 pymupdf / opencv / rapidocr）
python scripts/bootstrap_environment.py --setup-only

# 2. 批量填色
python scripts/bootstrap_environment.py --run -- batch ./plans --workers 4
#    → ./plans/填色/*.jpg
```

分步模式（调试或单张）：

```bash
python scripts/bootstrap_environment.py --run -- inspect plan.pdf
python scripts/bootstrap_environment.py --run -- render <workdir>
python scripts/bootstrap_environment.py --run -- segment <workdir>
python scripts/bootstrap_environment.py --run -- auto-classify <workdir>
python scripts/bootstrap_environment.py --run -- compose <workdir>
```

输出：每份源 PDF 一张 JPG，原始图纸完整 Multiply 叠加在填色之上——填充、标注、尺寸、家具、门弧全部保留。

## 依赖

Python 3.10+，依赖见 [`scripts/requirements.txt`](scripts/requirements.txt)：

```
pillow==12.3.0  numpy==2.5.2  opencv-python==5.0.0.93
pymupdf==1.28.2  rapidocr-onnxruntime==1.4.4
```

Windows 离线安装：下载 Releases 里的完整包（含 `wheelhouse/`），bootstrap 会自动 `--no-index` 离线安装。

## 安装成 agent skill

把整个目录（或 Releases 的 ZIP）交给你的 agent，让它读 `SKILL.md` 并执行 `scripts/bootstrap_environment.py --setup-only`。安装契约见 [`references/team-setup.md`](references/team-setup.md)。

- Hermes：`%LOCALAPPDATA%\hermes\skills\productivity\huxing-tianse`
- Codex：本地 Codex skills 目录下的 `huxing-tianse`

## 目录结构

```
SKILL.md                     agent 执行规约（规则、工作流、验收）
agents/openai.yaml           轻量 agent 元数据
assets/                      内置材质（木地板、石纹、灰、绿、白底）
references/
  lessons-learned.md         已验证的失败模式清单（值得先读）
  source-preparation.md      CAD 出图 / 图层契约
  batch-operations.md        批量操作与性能
  team-setup.md              团队安装与离线打包
  validation-log.md          验证记录与已修 bug
scripts/
  color_plan.py              主流程：inspect / render / segment / auto-classify / compose / batch
  bootstrap_environment.py   运行时发现、创建、离线安装
  check_material_assets.py   材质完整性校验
  package_skill.py           打分享包（带文件 hash manifest）
```

## 原理（一句话版）

PyMuPDF 逐 OCG 层渲染 → 用墙/窗/栏杆线围出闭合域 → RapidOCR 读房名并映射到连通域 → 按规则给每个域配材质 → 家具层扣白 → 原始渲染 Multiply 盖回去。

## License

MIT — 随便用、随便改，出图卖了也不用分我。留个 star 就行。

---

**English**: *huxing-tianse* is an agent skill that batch-colors layered architectural floor-plan PDFs into a fixed presentation style: warm wood for bedrooms, light stone for other unit floors, solid gray for building-public areas, pale green for terraces, white walls and furniture. Room labels come from RapidOCR on the isolated text layer; every unit is segmented and classified independently. Output is one JPG per source with the complete original linework multiplied on top. Python 3.10+, MIT licensed.
