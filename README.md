<div align="center">

# 在线硬件查询

质保查询 · NAND 物料识别 · 硬盘图片分析

[![version](https://img.shields.io/github/v/release/BA7LCY/kira_plugin_online_hardware?label=version&color=4e9a06)](https://github.com/BA7LCY/kira_plugin_online_hardware/releases)
[![KiraAI](https://img.shields.io/badge/KiraAI-%E2%89%A53.0.2-3d7fbf)](https://github.com/BA7LCY/kira_plugin_online_hardware)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab)](https://www.python.org/)
[![license](https://img.shields.io/github/license/BA7LCY/kira_plugin_online_hardware?label=license&color=9aa0a6)](https://github.com/BA7LCY/kira_plugin_online_hardware/blob/main/LICENSE)

**上手**　[30 秒上手](#30-秒上手) · [平时怎么说](#平时怎么说) · [常见问题](#常见问题)<br>
**细节**　[回复是怎么生成的](#回复是怎么生成的) · [功能细节](#功能细节) · [设置与参数](#设置与参数) · [更新日志](#更新日志)

</div>

在聊天里直接问硬盘还在不在保、查 NAND 颗粒参数，或者丢几张硬盘照片让 KiraAI 帮忙看看。插件只负责查数据：官网和第三方资料查到什么，就把**完整字段**交给当前对话的主模型；语气、称呼和表达方式，由主模型按当前人设自己组织。

三个能力都通过工具由主模型按你的问题自行调用，不用记命令，也不用先进某个菜单。主模型把任务交给子代理时，子代理同样可以使用这些工具；硬盘分析会先在后台运行，子代理可以继续查质保、NAND 或搜索，最后把任务号传回 `hardware_disk_inspection` 取报告并汇总给父代理。

> [!NOTE]
> 质保以各品牌官网结果为准，NAND 资料来自 iTXTech fdnext；图片识别和硬盘图片分析由视觉或大模型生成，可能存在误判，重要结论请以官方渠道核实。

> [!WARNING]
> **本插件的所有文件内容，全部由 AI 编写完成**，修改部分文字描述。作者不是专业开发者，本插件含人量不足 1%

> [!WARNING]
> 本插件和文档由 AI 生成，内容仅供参考，请仔细甄别。

## 30 秒上手

1. **放目录。** 把整个 `kira_plugin_online_hardware` 文件夹放进 KiraAI 数据目录的 `plugins/`，目录名别改；自定义过数据目录就按 KiraAI 里配的路径放。
2. **装依赖。** 用运行 KiraAI 的那个 Python 安装依赖：
   ```powershell
   python -m pip install -r data/plugins/kira_plugin_online_hardware/requirements.txt
   ```
3. **重启并启用。** 重启 KiraAI，或在插件管理里重载；然后启用「在线硬件查询」。要 KiraAI 3.0.2 或更新、Python 3.10 或更新。子代理协作与 `spawn_agent` 图片透传需要 KiraAI 3.5.4 及包含相应补丁的框架（见下方“子代理协作”）。
4. **按需配置。** 质保查询、NAND 查询和图片识别默认可用。图片识别留空 `vision_model` 时使用 KiraAI 默认 VLM。**硬盘图片分析默认关闭**，需要单独配置：打开 `inspect_enabled`，填写 `inspect_api_base`（HTTPS，以 `/responses` 或 `/chat/completions` 结尾）、`inspect_api_key` 和 `inspect_model`。
5. **直接开问。** 例如「查一下西数 WXA1A12345678 的质保」，或者发一张硬盘标签图问「这块盘过保了吗？」。

## 平时怎么说

不用背工具名，自然语言描述需求即可：

| 你想干什么 | 可以这么说 | 它会做什么 |
| --- | --- | --- |
| 查硬盘质保 | 「查一下西数 WXA1A12345678 的质保」「东芝这块盘还在保吗」 | 调质保查询；没给地区按默认地区查 |
| 看标签图查质保 | 发产品标签图：「这块盘还在保修内吗？」 | 从图中识别品牌和序列号，再调查询 |
| 查 NAND 颗粒 | 「查颗粒 MT29F64G08CBABA」 | 按 Part Number 查 fdnext |
| 解码 Flash ID | 「解码 Flash ID 89A4643CA57C00」 | 按 Flash ID 查 fdnext |
| 看芯片丝印 | 发 NAND 芯片丝印图：「这颗粒是什么型号？」 | 视觉识别型号或 Flash ID，再查资料 |
| 分析 HDD 照片 | 「这块机械盘有换标、翻新的痕迹吗？」 | 对照型号、盘体、接口和标签等证据 |
| 分析 SSD 照片 | 「看看这块 M.2 固态有没有改标或扩容风险」 | 核对规格、可见元件和丝印，提出上机复核建议 |

- 品牌、序列号或查询类型不明确时，主模型会先向你追问，而不是硬猜；质保品牌由主模型按规范品牌 ID 传入，插件不再维护别名配置。
- 可以直接说地区，比如「按美国地区查一下」；也支持「中国」「香港」「台湾」「美国」这些中文说法。
- 质保查询和 NAND 查询只使用 1 张图片；鉴伪请发同一块 HDD 或 SSD 的 1–3 张照片，推荐标签、接口和背面。无需拆盘或撕标。

## 回复是怎么生成的

工具不直接对用户发言，只把结果交回主模型：

1. 主模型根据你的请求决定何时调用 `hardware_warranty_check`、`hardware_nand_lookup` 或 `hardware_disk_inspection`；
2. 工具把官网或 fdnext 查到的**完整字段**作为工具结果返回；
3. 插件的系统提示要求：所有工具结果只提供事实和状态；序列号、型号、日期、保修状态必须以工具结果为准，工具没给出的信息不要编，查不到就说查不到；品牌、序列号或查询类型不明确时先追问；
4. 主模型按当前人设自由组织回复，不直接复读整段工具输出，插件也不在发送前做正则比对或替换回复。

NAND 查询的类型不再靠正则猜字符串形态，而是由主模型根据内容选择 `part_number` 或 `flash_id`；只发芯片图片时，由视觉识别确定型号和类型。

质保查询的序列号必须来自用户的原话，或者来自发送的产品标签图；模型凭空拼出的序列号会被拒绝，避免去查一个用户根本没给过的 SN。

硬盘图片分析在主会话中是**异步**的：工具受理后立刻返回「已开始后台分析」，主模型先简短告知你正在分析，不编造结论。分析完成后，插件参考 `kira_plugin_aiimg` 的返回方式，发布一条普通消息事件（`is_notice=False`、发送者 `system_proactive`、`is_mentioned=True`）把报告交回主会话，再由主模型按人设回复用户。报告正文放在事件的 `extra` 中并通过 `llm_request` 临时提示注入，不写入普通聊天历史，也不会产生 `system_message` 那种与其他插件不兼容的系统提示日志；事件发布失败时降级为直接发送报告正文。

### 子代理协作

鉴伪只需勾选 `hardware_disk_inspection`。从旧版升级时，请从子代理的工具列表移除 `hardware_inspection_result`，并将自定义提示词中的取报告调用改为下列第二步。主会话仍会自动收到报告，不需要轮询。

1. 启动：`hardware_disk_inspection(disk_type="m2_ssd", note="核对标签与主控")`。启动分析时应选择 `disk_type`：`hdd`、`ssd`、`m2_ssd`、`sata_ssd`、`enterprise_ssd`；无法判断时选 `auto`。`note` 可省略。HDD 使用历史增强提示词，SSD 使用独立专项提示词。子代理得到 `job_id` 后可以继续查质保、NAND 或搜索。
2. 取回：最终回答前用同一工具 `hardware_disk_inspection(job_id="启动时返回的原任务号", wait_seconds=30)`。无需重传图片，默认立即查询，每次最多等 30 秒；仍在分析时继续使用原任务号，不要重新启动。

- 只有发起任务的子会话可取回结果。任务默认保留 30 分钟，每个子会话最多 2 个、插件全局最多 8 个；容量不足时优先清理已完成任务，卸载时取消未完成任务。
- 三个工具均声明 90 秒调用超时；不支持工具级超时的 KiraAI 版本使用全局设置。独立的后台分析不占用工具调用时间。
- 子代理需要看图片时，由父代理在 `spawn_agent` 的 `image_paths` 中传入 KiraAI 数据目录内的本地图片路径（例如 `data/temp/photo.jpg`，最多 3 张、单张不超过 20 MiB）；插件会从子代理消息中读取这些图片。
- 子代理的 `event.sid` 是父会话标识，插件使用 `event.target_session` 判断当前是子代理，因此不会把子代理的任务结果发到父会话。

## 功能细节

### 质保查询

- **支持品牌**：西部数据、东芝、闪迪、致态（长江存储）。其他品牌暂不支持自动质保查询，主模型会直接说明，不会调用工具或假装查询。
- **支持地区**：中国（CN）、中国香港（HK）、中国台湾（TW）、美国（US）；未指定时使用 `warranty_default_region`。
- **字段**：品牌、序列号、质保状态、型号、描述、到期日期（有结果时）、地区、官方来源链接。
- **缓存**：查询结果会按「品牌 + 地区 + 序列号」缓存在插件数据目录的 `cache.json`，默认保留 7 天；重复查询直接返回缓存结果。
- **致态**：使用 ddddocr 自动识别官网验证码，最多重试 5 次、间隔 3 秒；官网限流或验证码识别失败时返回失败说明。
- **图片识别**：可从产品标签图提取品牌与序列号，默认使用 KiraAI 默认 VLM；也可配置主视觉模型和备用模型列表。

### NAND 物料识别

- 数据来自 [iTXTech fdnext](https://fm.itxtech.org)，默认接口为 `https://fdnext.itxtech.org`，也可以修改 `nand_api_base`。
- 支持两类输入：厂商型号（Part Number，走 `/parts/decode`）和十六进制 Flash ID（走 `/identifiers/decode`）。
- 返回型号、厂商、颗粒参数分组字段、支持主控数量等信息，并附来源地址。
- 支持从 NAND 芯片丝印图片识别；识别的查询类型也由模型判断，不再根据字符串形状设固定正则规则。

### 硬盘图片分析

- 默认关闭。启用后，同一块 HDD 或 SSD 的 1–3 张原图和补充说明会发往配置的独立 HTTPS 多模态接口，建议拍照前遮挡 PSID 等敏感信息。单张最大 20 MiB，支持 JPEG / PNG / WebP / GIF；分析默认超时 180 秒。
- 启动分析时，调用工具的模型应选择 `disk_type`：`hdd`（机械盘）、`m2_ssd`（M.2，含 SATA）、`sata_ssd`（2.5 英寸 SATA 固态）、`enterprise_ssd`（U.2/U.3、SAS 固态、EDSFF 等）；只确认是固态时用 `ssd`，图片无法判定时用 `auto`。带 `job_id` 取报告时无需重复传 `disk_type`。HDD 路由到历史增强提示词，SSD 路由到独立专项提示词；分析模型仍会用原图复核类型，不适用的规则不得作为证据。每次分析只发一次请求，不另调分类模型。
- 接口地址支持 Responses 风格（以 `/responses` 结尾，工具使用 `google_search`）和 Chat Completions 风格（以 `/chat/completions` 结尾，工具使用 `web_search`）；旧配置只写到 `/v1` 且无查询串时，会按 `/v1/responses` 处理。模型或网关需要支持图片输入和联网搜索。
- HDD 报告沿用「未发现明显矛盾」「发现可疑矛盾」「证据不足」三档结论。
- SSD 报告分为鉴定结论、关键信息与联网核验摘要、核心核验点、最终判定与建议。首行结论为「原厂真盘」「高度疑似假盘」「疑似翻新改标」或「信息不足无法定论」。核对型号、料号、容量、供电、时间线、PCB 测试焊盘与元器件布局、印刷和包装。比较板型时需考虑容量、正反面和 PCB 修订差异，不能仅凭焊盘密集判假。
- 上述结论是模型对照片的判断，不是厂商认证。照片不能证明全新、实际容量、SMART 清零或颗粒等级；如需写入验容，务必先备份并确认目标是空盘。
- 后台任务在插件卸载时会取消；同一事件已有分析在运行时不会重复提交，工具会提示正在分析中。子代理任务结果默认保留 30 分钟，超时或超过容量上限时旧任务会被清理。

## 设置与参数

### 质保查询

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `warranty_enabled` | `true` | 是否启用质保查询 |
| `warranty_default_region` | `CN` | 默认地区，可选 `CN` / `HK` / `TW` / `US` |
| `warranty_cache_ttl_seconds` | `604800` | 查询结果缓存秒数，默认 7 天 |
| `warranty_timeout_seconds` | `15` | 官网请求超时（秒） |

品牌别名不再作为插件配置项维护：主模型根据用户的话选择规范品牌 ID，无法确定时先向用户追问，或让用户发送标签图。

### NAND 查询

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `nand_enabled` | `true` | 是否启用 NAND 查询 |
| `nand_api_base` | `https://fdnext.itxtech.org` | fdnext API 地址；留空时使用官方云端 |
| `nand_timeout_seconds` | `15` | fdnext 请求超时（秒） |

### 图片识别

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `vision_enabled` | `true` | 是否启用图片识别；关闭后只能手动提供序列号或型号 |
| `vision_model` | 空 | 主视觉模型；留空使用 KiraAI 默认 VLM |
| `vision_fallback_models` | `[]` | 备用视觉模型，按顺序尝试；留空时不额外 fallback |
| `vision_timeout_seconds` | `60` | 视觉请求超时（秒）；`0` 表示不设置插件侧超时 |
| `vision_image_prompt` | 空 | 产品标签识别提示词；留空使用内置提示词 |
| `vision_nand_prompt` | 空 | NAND 图片识别提示词；留空使用内置提示词 |

### 硬盘图片分析

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `inspect_enabled` | `false` | 是否启用硬盘图片分析 |
| `inspect_api_base` | 空 | HTTPS 接口完整地址，以 `/responses` 或 `/chat/completions` 结尾 |
| `inspect_api_key` | 空 | 分析接口密钥（敏感字段） |
| `inspect_model` | 空 | 支持图片和联网搜索的模型名 |
| `inspect_timeout_seconds` | `180` | 后台分析超时（秒），不受 KiraAI 工具调用超时限制 |

## 常见问题

<details>
<summary>▸ 为什么我提供的序列号被拒绝了？</summary>

质保工具要求传入的序列号必须在用户当前消息中出现（按字母数字归一化后匹配）；模型自己补全或编造的序列号会被拒绝。请检查 SN 是否完整、是否和原话一致，或者直接发产品标签图片让插件识别。

</details>

<details>
<summary>▸ 发图后没有出查询结果怎么办？</summary>

先确认 `vision_enabled` 开启，且 KiraAI 默认 VLM 可用，或配置了 `vision_model` / `vision_fallback_models`。插件不内置识别失败的固定回复文案，识别失败会作为工具结果交回主模型，由主模型按当前人设告诉你原因。

</details>

<details>
<summary>▸ 硬盘图片分析已经开始，但迟迟没有报告？</summary>

硬盘分析默认关闭，需要先打开 `inspect_enabled` 并配置 `inspect_api_base`、`inspect_api_key`、`inspect_model`。接口必须使用 HTTPS，并支持图片与联网搜索；也可以查看 KiraAI 日志中的 `online_hardware` 警告。默认后台超时是 180 秒，超时会返回未完成原因，不会占用主模型工具调用时间。子代理场景下，请确认子代理在最终回答前带原 `job_id` 再次调用 `hardware_disk_inspection` 取回报告；任务默认保留 30 分钟。

</details>

<details>
<summary>▸ 硬盘分析会百分百鉴真伪吗？</summary>

不会。它只根据照片可见内容和可查资料判断是否存在明确矛盾或证据不足；照片模糊、不是同一块盘或缺少关键照片时，会按证据不足处理。没有明显异常也不等于证明原装或全新。

</details>

<details>
<summary>▸ 为什么 NAND 查询不再自动判断类型？</summary>

字符串形态相似的输入不一定应该走同一条查询路径，所以查询类型 `part_number` 或 `flash_id` 由主模型根据用户给出的内容选择；只发芯片图片时由视觉识别决定。内容不明确时模型会先询问，而不是靠固定正则猜测。

</details>

<details>
<summary>▸ 图片识别失败会不会发固定的错误话术？</summary>

不会。插件不内置识别失败的回复文案，识别成功或失败的结果都作为工具结果交给主模型，由主模型按人设组织回复，但事实部分仍以工具结果为准。

</details>

## 更新日志

### 1.3.0

- 硬盘鉴伪统一使用 `hardware_disk_inspection`，子代理传 `job_id` 取回报告，无需另配结果工具。主会话仍自动回报。
- 支持 HDD 和 SSD，按初判盘型选择检查规则；报告保留证据局限、复核建议及来源。
- SSD 采用四档结论。只有背面照片时，专项核对公版 PCB、测试焊盘布局、背标印刷及认证标志。

### 1.2.1

- 修复主 AI 能力提示早于子代理工具过滤注入的问题：将 `llm_request` 钩子优先级调整为 `-110`，确保 `exclude_tools_from_main` 生效后不会再向主 AI 注入已移除的硬件工具提示。

### 1.2.0

- 子代理硬盘图片分析改为轮询式异步：`hardware_disk_inspection` 立即返回 `job_id`，新增 `hardware_inspection_result(job_id, wait_seconds=0..30)`；子代理可以继续其他查询，最后取回报告。
- 子代理任务绑定当前子会话，默认保留 30 分钟；每个子会话最多 2 个、插件全局最多 8 个，插件卸载时取消未完成任务。
- 主会话的异步报告流程保持不变；工具超时调整为：质保/NAND/硬盘分析启动 90 秒，结果查询 45 秒。

### 1.1.0

- 适配 KiraAI 子代理：能力提示按当前请求实际挂载的工具注入；子代理调用硬盘图片分析时同步等待结果，由子代理整理后返回父代理。
- 工具级超时：质保和 NAND 为 90 秒，硬盘图片分析为 210 秒；旧框架自动回退到全局超时设置。
- 配合 KiraAI 3.5.4 框架补丁，支持 `spawn_agent` 通过 `image_paths` 向子代理传递本地图片。
- 明确工具结果只提供事实和状态，由调用方决定如何呈现，避免与子代理的汇报职责冲突。

### 1.0.0 正式版

- 首个正式版：基于 KiraAI 原生插件框架提供质保查询、NAND 物料识别和硬盘图片分析三个工具。
- 质保查询支持西部数据、东芝、闪迪、致态，支持地区选择和 7 天缓存。
- NAND 查询接入 iTXTech fdnext，支持 Part Number 与 Flash ID，查询类型由主模型判断。
- 支持产品标签和 NAND 芯片图片识别，可配置主视觉模型与备用视觉模型。
- 硬盘图片分析改为后台异步任务，完成后以普通消息事件和 `llm_request` 提示把报告交回主模型。
- 三个工具只返回事实和状态，回复统一由主模型按人设组织；品牌由主模型传入规范 ID，不确定时先追问，不维护别名配置。
- 提供 WebUI 配置项与图标。

## 许可证

本项目采用 [AGPL-3.0](LICENSE) 授权。
