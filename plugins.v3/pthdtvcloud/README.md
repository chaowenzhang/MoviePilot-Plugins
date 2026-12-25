# 高清剧集网（云盘版）PthdtvCloud

MoviePilot V3 独立插件：沿用高清剧集网（pthdtv）的登录搜索、标题识别、延迟取种与统计能力，可选接入教父磁力站并按显式 media 映射保守合并结果；针对 STRM/云盘玩家，优先把本插件搜索到的资源提交到 OpenList 离线下载（默认 `GuangYaPan`），成功后移动到待整理目录，由 MoviePilot 目录监控自动整理；失败或超时可选择回退本地下载器。

> 本插件只处理高清剧集网（本插件自己）的资源。PT 站点种子/资源完全不由本插件接管，download 钩子会返回 `None`，交回 MoviePilot 原生下载流程。

## 依赖与前置条件

- MoviePilot V3，`system_version >= 3.3.0`。
- OpenList **v4.2.10+**，并已配置好光鸭驱动与名为 `GuangYaPan` 的离线下载工具（`offline_tool` 默认 `GuangYaPan`）。
- MoviePilot「设置 → 存储」中已配置一个 **`type=alist`** 的 OpenList 存储实例；插件只接受 `type=alist`（不接受 `alistgo` 等其他类型）。
- 插件运行时通过 MoviePilot 公开 SDK `app.sdk.services.StorageHelper` 实时读取该存储实例的最新 `config`（`url`、`token` 或 `username`/`password`），不会把凭据重复保存到插件配置，也不缓存过期凭据。日志和异常中的 token、账号密码、带敏感参数的 URL 会脱敏。
- 云收藏优先直接把磁力链接（由种子 `info_hash`、名称与 `trackers` 组装）提交给 OpenList/光鸭；光鸭会按 BT 任务解析出真实媒体文件。签名取种地址主要用于 MoviePilot 宿主拉取种子附件（可配置 `callback_base_url` 或使用可访问的 `APP_DOMAIN`）。

- 搜索结果在返回前按分辨率（2160p > 1080p）、HDR/杜比视界、50/60fps、片源（REMUX/BluRay/WEB-DL）、编码、音轨与体积综合排序，高画质资源优先；若需更精细的取舍仍可在 MoviePilot 过滤规则中用 `>` 配置优先级层级。

## MoviePilot 两套目录设置

在 OpenList 中准备两个不同的路径（都是 OpenList 路径，必须以 `/` 开头，不能是根目录 `/`，不能相同或互相嵌套）：

| 配置项 | 用途 | MoviePilot 目录监控 |
| --- | --- | --- |
| `cloud_temp_dir` 云添加临时目录 | 每次云收藏在其下创建唯一任务子目录 `pthdtv-<timestamp>-<随机>`，不影响其他任务 | **不要监控** |
| `cloud_pending_dir` 待整理目录 | 云收藏成功并校验落地文件后，移动临时任务子目录顶层文件/目录到这里 | **配置目录监控**，自动整理生成整理历史并刷新订阅 |

建议：

1. 两个目录都在同一个 OpenList 可写挂载下；
2. 待整理目录单独建一个 MoviePilot 目录监控，不要和临时目录共用；
3. 若待整理目录已存在同名文件/目录，插件不会启用覆盖，会按失败路径记录中文错误并停止移动，需人工处理同名项后重试。

## 配置项

| 字段 | 说明 | 默认值 |
| --- | --- | --- |
| `enabled` | 启用插件并参与搜索/下载 | 关闭 |
| `base_url` | 高清剧集网站点地址 | 内置站点地址 |
| `callback_base_url` | 可选，插件签名取种地址的基础地址（宿主/旧地址兼容使用，云收藏优先使用 magnet）；留空优先使用 `APP_DOMAIN`，再退化到本机回环端口 | 空 |
| `username` / `password` | 高清剧集网站点账号密码（与云盘 OpenList 凭据无关） | 空 |
| `jiaofu_enabled` | 启用教父磁力站搜索合并（仅 page 首次搜索查询；失败不影响高清剧集网结果） | 关闭 |
| `jiaofu_host` | 教父磁力站域名（可带 `https://`，自动规范化） | `www.xn--74qz10cqsltibh40akss.com` |
| `jiaofu_username` / `jiaofu_password` | 教父磁力站账号密码；密码与持久化 Cookie 不写入日志/错误 | 空 |
| `min_interval` | 站点请求最小间隔（秒） | `0.3` |
| `cache_ttl` | 搜索缓存（秒） | `300` |
| `site_order` | 站点排序值 `0-999`，越小越靠前 | `0` |
| `resource_priority` | 资源优先级 `0-999`，越大越优 | `100` |
| `max_posts` | 单次最多处理帖子数 | `200` |
| `max_pages` | 最多搜索页数（最多 5 页） | `5` |
| `max_attachments` | 每帖最多附件数 | `2` |
| `openlist_storage` | 从 MoviePilot 已配置存储中选择的 `type=alist` 实例 ID | 空 |
| `cloud_temp_dir` | OpenList 云添加临时目录（不监控）；配置页提供已有目录候选并可手输 | 空 |
| `cloud_pending_dir` | OpenList 待整理目录（监控整理到库）；配置页提供已有目录候选并可手输 | 空 |
| `offline_tool` | OpenList 离线下载工具；配置页自动读取当前路径可用工具供下拉/可手输 | `GuangYaPan` |
| `keep_failed_cloud_temp` | 失败/超时后是否保留本次云添加临时子目录（排障用）；默认关闭（成功/失败都清理） | 关闭 |
| `delete_policy` | 兼容旧配置的删除策略字段；表单已简化为上面的开关 | `delete_on_upload_succeed` |
| `cloud_timeout_seconds` | 云收藏轮询超时（秒），超时后取消任务并按失败清理 | `30` |
| `cloud_poll_seconds` | 轮询间隔（秒）；OpenList 状态约有 10 秒缓存，可按需调整 | `5` |
| `fallback_downloader` | 可选回退下载器实例名；留空表示失败/超时后不再提交 MoviePilot 下载器；选择后失败/超时调用该下载器下载到专用目录，完成后自动上传待整理目录并清理下载器任务 | 空 |
| `qb_download_dir` | 使用回退下载器时必填；MoviePilot 与下载器容器共享的本地下载目录（如 `/strm/pthdtvcloud`）。插件只监控该目录下自己创建的 `pthdtv-<timestamp>-<随机>` 任务子目录；不要给此目录配置 MoviePilot 目录监控 | 空 |
| `cleanup_duplicates` | 启用整理完成后自动清理同集低码率重复文件：按 `SxxEyy` 分组，保留单集体积更大的版本，删除云端低码率文件与本地旧 `.strm`，并把 Emby `links` 下的 `.strm` 指向保留版本 | 开启 |
| `smartstrm_enabled` | 启用整理完成后联动 SmartStrm | 关闭 |
| `smartstrm_webhook_url` | SmartStrm 系统设置 → Webhook 中的完整 Webhook 地址（含 `/webhook/<token>`，属敏感凭据，日志/错误不输出） | 空 |
| `smartstrm_task_name` | SmartStrm 默认任务名；路径映射未匹配或未配置映射时使用，多个任务名可用逗号分隔 | 空 |
| `smartstrm_path_map` | 可选，多行映射，每行 `整理后媒体库路径前缀=SmartStrm任务名`，多个任务名可用逗号分隔；配置映射后优先按最长前缀匹配，未匹配则不触发 | 空 |
| `smartstrm_delay_seconds` | 通知 SmartStrm 后延迟执行秒数 | `0` |
| `smartstrm_debounce_seconds` | SmartStrm 同一任务防抖秒数，避免连续整理多集时重复触发 | `60` |
| `log_level` | 日志等级：`simple` 精简（默认，仅关键结果与失败）、`standard` 标准（含流程/搜索/通知）、`debug` 调试（含轮询与详细排查） | `simple` |

在 MoviePilot 整理完成（`TransferComplete` / `SubtitleTransferComplete`）后，插件会自动检查待整理目录：删除已不再包含视频/字幕的残留目录，以及根目录下广告图片、文本、旧 `torrent` 等非媒体文件；仍含视频或字幕的目录不会被误删。

## 教父磁力站接入（可选）

启用 `jiaofu_enabled` 并填写完整账号后，插件在首次搜索（`page=0`）同时查询教父磁力站并合并搜索结果；教父登录采用纯 Python PoW（`/res/pow`）+ 表单登录，Cookie 使用插件数据持久化，不依赖 Node，失败只记录脱敏警告，不影响高清剧集网结果。

- **显式 media 映射优先**：`father_mapping.py` 内置验证报告中的 129 个 `(dir, id)` 显式映射，覆盖电视剧/动画/电影、同名区分（斗破真人/动画、凡人真人/动画、三体三版、满江红电影/1992 剧）、乡村爱情副标题→季号、斗破特别篇 S0 与年番 S5 折算、凡人各 cour 连续集号、完美世界/神墓/沧元图/遮天范围、国际多季剧与电影系列。
- **保守回退**：未收录 media 仅在能唯一确定 show/season/年份/集号范围，且无合集/多季包/多版本歧义时才输出；否则跳过并写 debug 日志，绝不默认按 S1 兜底或跨 TMDB 合并。
- **强制过滤**：TV 多季包/合集、电影三部曲/多部合集/Collection、其它部/续集磁力、特别版/周年纪念版（含三体 2023 页面 26 集周年纪念版）、无映射/冲突版本、越界集号、电影残留 `Sxx`、明显广告/无关条目均拒绝。
- **用户确认排除/边界**：遮天年番2/3 与沧元图3 标记 `needs_review` 暂不自动匹配；遮天年番1 磁力范围超出映射 `1-53` 拒绝；乡村爱情 S4/S6/S7 教父无条目，不产生候选；凡人年番4 限制在 `E177-E205`（TMDB 上限 213）；斗破年番4 映射 `S5 E158-E209`（当前 0 磁力）；三体美版使用英文主标题 `3 Body Problem (2024)`。
- **规范化与标签**：TV 标题为 `{中文名} {英文名?} ({首播年}) S{season:02d}E{start:02d}[-E{end:02d}] {质量}`，电影为 `{中文名} {英文名?} ({年}) {质量}`；站点副标题/年番/特别篇/原始磁力标题放 `description`；`site_name=教父磁力站`、`site_cookie` 为插件可识别 marker，labels 含教父标记、质量标签与 `PTHDTV_BITRATE_*` 档位标签。
- **下载**：教父返回的 `enclosure` 为 magnet；下载入口支持 hex/base32 `btih` 与 `dn` 标题，返回真实 info_hash，复用现有 OpenList 云收藏与 qB 回退（magnet 无本地种子文件且 episodes 为空时按整包/手动处理，不误拒绝并保留广告过滤规则）。失效 hash 会写入 `invalid_hashes` 冷却 7 天，后续教父/高清剧集网搜索结果跳过同 hash，download 入口快速拒绝。

## 删除策略语义

插件既把 `delete_policy` 透传给 OpenList `POST /api/fs/add_offline_download`，也由插件自身按任务结果清理**本次唯一任务临时子目录**（绝不删除其他文件）：

| `delete_policy` | 成功（校验文件并移动到待整理目录后） | 失败/超时（取消任务后） |
| --- | --- | --- |
| `delete_on_upload_succeed`（上传成功后删除） | 删除本次临时子目录 | 保留并记录路径供人工处理 |
| `delete_on_upload_failed`（上传失败时删除） | 保留并记录路径 | 删除本次临时子目录 |
| `delete_never`（从不删除） | 保留并记录路径 | 保留并记录路径 |
| `delete_always`（总是删除） | 删除本次临时子目录 | 删除本次临时子目录 |

- 失败/超时后无论删除与否，只要配置了 `fallback_downloader`，都会回退调用该下载器；清理报错只记录日志，不阻断回退。
- 主配置表单已精简：站点地址、轮询/缓存/站点排序/最大数量、SmartStrm 延迟与防抖等移入“高级设置”折叠区；`offline_tool`/`cloud_temp_dir`/`cloud_pending_dir`/`qb_download_dir` 在打开配置页时自动生成候选（OpenList 读取失败时仍可手动输入，不阻塞表单）。
- 未配置 `fallback_downloader` 时，失败/超时后不会自动落到 MoviePilot 默认下载器。
- 成功时返回带种子 info_hash 的非空四元组，阻止 MoviePilot 继续调用默认下载器。

## 回退 qB 下载闭环

配置 `fallback_downloader` 为 qB 实例并填写 `qb_download_dir` 后，云收藏失败/超时按以下闭环处理：

1. 在 `qb_download_dir` 下创建本次唯一任务子目录 `pthdtv-<timestamp>-<随机>`，把该目录作为 qB 保存路径提交下载；继续沿用广告过滤、集数推导和 `custom_words` 规则；
2. 插件通过 MoviePilot 定时服务每 30 秒只检查自己记录的回退任务，只认 `qb_download_dir` 中该任务子目录；
3. qB 下载完成后校验本地视频/字幕文件，排除 `.!qB` 未完成临时文件与广告附件；
4. 通过 OpenList `/api/fs/put` 流式上传到 `cloud_temp_dir` 下本次任务子目录；超过 4MB 的文件自动使用 OpenList multipart 接口（`/api/fs/multipart/init|chunk|complete|status|abort`）按 4MB 分块上传并轮询状态，规避反向代理单请求超时；逐文件校验远端存在且大小一致后整体移动到 `cloud_pending_dir`，避免半成品被目录监控提前整理；
5. 上传成功后调用 qB 模块 `remove_torrents(delete_file=True)` 删除 qB 任务与本地下载文件；清理失败保留“等待清理 qB 任务”状态下次只重试清理，不重复上传；
6. 待整理目录之后的 MoviePilot 监控整理、订阅刷新与整理后残留清理完全沿用云收藏流程。

注意：

- `qb_download_dir` 必须是 MoviePilot 与 qB 容器都能访问的同一物理目录（同一路径或各自挂载到同一物理路径；本插件按同一绝对路径传入 qB 并从本地读取上传）；
- `cloud_temp_dir`、`cloud_pending_dir` 仍需配置合法且互不嵌套；
- 上传失败会删除本次临时半成品并保留 qB 任务与本地文件重试，重试 3 次仍失败标记失败；qB 任务已完成但未发现完整视频文件时同样只标记失败并保留文件。
- 下载失效判定默认：长时间无进度超过 3 小时、持续速度低于 50 KB/s 超过 12 小时、或超过 24 小时硬超时。命中后按安全范围清理：调用下载器 `remove_torrents(delete_file=True)`、删除专用本地任务目录、清理云端临时/待整理目录对应任务目录、回退任务标 failed，并把 info_hash 持久化到 `invalid_hashes` 冷却 7 天；后续搜索跳过同 hash，download 入口快速失败；清理原因日志脱敏不输出凭据。

## 高码率优先与洗版重复清理

- 搜索返回的资源会按标题中的集数范围与种子体积计算单集平均体积，并添加 `PTHDTV_BITRATE_4/3/2/1/0` 标签（4 档最高）。可在 MoviePilot 自定义规则中添加匹配 `labels` 的规则（如 `BITRATE4` 匹配 `PTHDTV_BITRATE_4`），再在剧集画质规则组里按 `4K & HDR & BITRATE4 > 4K & HDR & BITRATE3 ...` 排列，避免低码率 50fps 覆盖高码率 HDR。
- 整理完成后（`TransferComplete`）自动清理对应季目录：支持直接扫描 OpenList 云端季目录（如 `/光鸭/strm/电视/...`）按 `SxxEyy` 分组保留体积更大的版本并删除低码率云端文件；若运行环境存在本地 `links`/`source` 目录则同时删除旧源 `.strm` 并把 `links` 下对应 `.strm` 修正为指向保留版本。仅处理电视剧路径，读取不到云端列表时跳过，不误删。
- 可通过插件 API `POST /api/v1/plugin/PthdtvCloud/cleanup-duplicates` 手动清理指定季目录，JSON 支持 `{"path": "/光鸭/strm/电视/国产剧/.../Season 1"}`（OpenList 路径，直接清理云端）或 `{"path": "/media/strm/links/电视剧/.../Season 1"}`（本地 links/source 联动），也支持 `{"paths": [...]}`。清理开关 `cleanup_duplicates` 默认开启。

## SmartStrm 整理后联动

启用 `smartstrm_enabled` 并配置 Webhook 地址后，当 MoviePilot 完成来自 `cloud_pending_dir` 的整理任务（`TransferComplete` 事件）时，插件会按 SmartStrm 开发者接口发送请求：

```json
{
  "event": "a_task",
  "task": {"name": "电视剧"},
  "delay": 0,
  "debounce": 60
}
```

- 仅响应本插件任务（整理源路径位于 `cloud_pending_dir` 下）的整理完成事件；PT 或其他来源的整理不会触发；
- `SubtitleTransferComplete` / 音频整理完成事件不会重复触发；
- 任务名解析：优先按 `smartstrm_path_map` 的媒体库路径前缀匹配（最长前缀优先），未配置路径映射时使用 `smartstrm_task_name`；
- 支持 `smartstrm_delay_seconds` 延迟与 `smartstrm_debounce_seconds` 防抖；
- 通知失败自动重试一次并记录到插件数据页统计，不阻断原整理流程；
- Webhook 地址含 token，插件日志、错误信息与数据页记录均不输出完整 URL/token；连接测试只校验配置格式，不会主动触发 SmartStrm 任务。

SmartStrm 侧可参考当前任务配置填写示例：

```text
/光鸭/strm/电视=电视剧
/光鸭/strm/电影=电影
```

## GuangYaPan 同盘直落注意

OpenList v4.2.10 的 `GuangYaPan` 离线下载工具会先解析资源再创建任务：

- 如果所选 alist 存储实例挂载的 OpenList 存储本身就是光鸭（GuangYaPan），OpenList 会直接落到传入的任务子目录（同盘直落），无需额外配置 OpenList 的 `GuangYaPan` 临时目录；插件仍按删除策略清理自己创建的 `pthdtv-...` 临时子目录。
- 如果目标不是光鸭原生存储，OpenList 要求先在「OpenList 设置 → 离线下载 → GuangYaPan」配置一个临时目录，否则工具不可用。
- 光鸭返回 `partially completed` 时，OpenList 自身可能将其视作完成并触发转存；本插件轮询会识别 `partially completed` 状态文本，按**失败**处理，不会把它当成功移动到待整理目录。
- add_offline_download 是异步接口，HTTP 200 不代表添加成功；OpenList 任务状态约有 10 秒缓存。插件以任务最终状态与落地文件递归校验为准。

## 与原版 Pthdtv 的关系

- 原版 `Pthdtv` 保持不变；`PthdtvCloud` 是独立插件目录与独立配置前缀 `pthdtvcloud_`。
- 两者搜索来源与功能高度重叠，**建议二选一启用**，避免同站资源被重复接管、统计混淆或下载钩子归属不清。
- 非本插件 own 的资源（例如 PT 站点种子）在 download 钩子直接返回 `None`，不尝试云收藏、不强制改下载器。

## 测试连接与配置校验

插件详情 API：`POST /api/v1/plugin/PthdtvCloud/test`（需要登录态 Bearer），依次校验并返回中文错误；`POST /api/v1/plugin/PthdtvCloud/retry-fallback` 可将本地文件仍存在的失败回退任务重置为待上传重试，传入 JSON `{"hash": "任务hash"}` 时只重试指定任务；插件数据页“最近回退下载任务”中可恢复的失败任务提供“重试上传”按钮：

1. 云添加临时目录/待整理目录合法且不重叠；
2. 已选择 OpenList 存储实例，且该实例存在、`type=alist`、地址与凭据可用；
3. OpenList 可连接且鉴权成功；
4. 指定路径下 `offline_tool` 可用。

配置保存后也可通过插件数据页查看最近云收藏记录、最近回退下载任务阶段、回退上传/清理计数与临时目录清理统计。

## 订阅状态与整理验证提示

云收藏成功后文件被移动到 `cloud_pending_dir`，由 MoviePilot 目录监控/整理流程生成整理历史和刷新订阅。插件本身不直接写 MoviePilot 整理历史，因此：

- 首次使用请在真实 MoviePilot 中确认待整理目录已配置监控且整理规则覆盖该目录；
- 观察整理完成后订阅进度/已下载状态是否刷新；该状态由 MoviePilot 的整理/订阅链决定，需要用户自行验证；
- 若整理未发生，优先检查目录监控路径映射、存储挂载与文件权限。

## 故障排查

| 现象 | 排查方向 |
| --- | --- |
| 测试连接提示未找到存储实例/不是 alist | 确认 MoviePilot 已配置存储实例且类型为 `alist`，重新保存插件配置以刷新选项 |
| 测试连接提示认证失败 | 检查该存储实例的 `url`（可带 `/dav`，插件会自动规范化为 API 根）、token 或用户名密码是否有效；插件不保存凭据副本 |
| 测试连接提示工具不可用 | 确认 OpenList v4.2.10+、光鸭存储与 `GuangYaPan` 离线下载工具已配置；非光鸭存储需配置 GuangYaPan 临时目录 |
| 云收藏失败/超时 | 查看插件日志与数据页最近记录；确认 OpenList 可访问 `callback_base_url`/`APP_DOMAIN`；必要时检查光鸭解析失败日志并确认 magnet 是否可用 |
| 落地项名为 `torrent`/只有 `.torrent` 文件 | 光鸭把 HTTP 种子地址当普通文件下载了；v1.0.4 起云收藏优先提交 magnet 不再产生该文件，校验发现只落地种子时也会判失败并重试；请清理待整理目录里历史残留的 `torrent` 文件 |
| 移动到待整理目录失败并提示同名项 | 待整理目录存在同名文件/目录，插件为防覆盖已终止；处理同名项后重试 |
| 文件已在待整理目录但 MoviePilot 不整理 | 检查待整理目录是否在 MoviePilot 目录监控范围内、路径映射和权限 |
| 超时/失败后希望本地下载 | 配置 `fallback_downloader=qb` 与 `qb_download_dir`；插件会沿用原版广告附件过滤、集数推导与 `custom_words` 规则提交 qB，并在完成后上传待整理目录、清理 qB 任务与本地文件 |
| SmartStrm 未触发任务 | 确认 `smartstrm_enabled` 开启、Webhook 地址来自 SmartStrm 系统设置 → Webhook、任务名存在于 SmartStrm、`smartstrm_path_map` 路径前缀能匹配整理后的媒体库目标路径；查看插件日志与数据页 SmartStrm 失败计数 |
| 回退上传失败 | 查看插件日志与数据页回退任务说明；确认 `/api/fs/put` 可达、`cloud_temp_dir`/`cloud_pending_dir` 可写、待整理目录与 qB 下载目录未被同名项占用；上传失败保留 qB 文件重试 |

## 本地测试

单元测试全部使用 mock，不连接线上站点或 OpenList。测试命令示例（按当前环境的 Python 依赖执行）：

```bash
PYTHONPATH=/tmp/opencode/pydeps:/path/to/moviepilot python3 -m pytest tests/v3/pthdtvcloud/test_plugin.py -q
```

语法检查：

```bash
python3 -m py_compile plugins.v3/pthdtvcloud/__init__.py \
  plugins.v3/pthdtvcloud/openlist.py \
  plugins.v3/pthdtvcloud/bt_site.py \
  plugins.v3/pthdtvcloud/bt_torrent.py
```
