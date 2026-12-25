# MoviePilot Plugins

个人 MoviePilot V3 插件仓库，按官方插件市场规范组织，支持在 MoviePilot「插件市场设置」中填写本仓库地址安装。

## 插件列表

| 插件 ID | 名称 | 说明 |
| --- | --- | --- |
| `Pthdtv` | 高清剧集网 | 接入高清剧集网（pthdtv）作为搜索来源，支持优先从该站下载，未命中时回退其它站点。 |
| `PthdtvCloud` | 高清剧集网（云盘版） | 高清剧集网搜索来源（可选接入教父磁力站）+ OpenList 离线下载（默认 GuangYaPan）到云盘并移动到待整理目录，失败/超时可回退本地下载器；仅处理本站及已接入教父资源，不接管 PT 资源。 |

## 目录结构

```text
.
├── package.v3.json           # V3 插件市场索引
├── plugins.v3/
│   ├── pthdtv/               # 高清剧集网插件源码
│   │   ├── __init__.py
│   │   ├── bt_site.py        # Discuz 登录/搜索/帖子/种子下载
│   │   ├── bt_torrent.py     # bencode 种子解析
│   │   └── README.md
│   └── pthdtvcloud/          # 高清剧集网（云盘版）独立插件源码
│       ├── __init__.py
│       ├── bt_site.py
│       ├── bt_torrent.py
│       ├── father_site.py    # 教父磁力站纯 Python 客户端（PoW 登录/Cookie 持久化）
│       ├── father_mapping.py # 教父 media 显式映射表（129 个已验证目标）
│       ├── father_matcher.py # 教父标题规范化与保守匹配/过滤
│       ├── openlist.py       # OpenList v4.2.10 API 客户端与脱敏
│       └── README.md
├── icons/                    # 插件图标（可选）
└── tests/v3/
    ├── pthdtv/test_plugin.py
    └── pthdtvcloud/
        ├── test_plugin.py
        └── test_father_site.py
```

## 使用方式

1. 将本仓库推送到 GitHub 的 `main` 分支。
2. 在 MoviePilot 的插件市场设置中把仓库地址加入 `PLUGIN_MARKET`（多个地址用英文逗号分隔）。
3. 刷新插件市场，安装并启用「高清剧集网」插件，填写站点地址、用户名、密码。
4. 在「设置 → 规则 → 下载规则」中把「站点优先级」放在第一位，并确保 PT 站点优先级 ≥ 1。

本地开发时可把仓库目录挂进容器，设置环境变量 `PLUGIN_LOCAL_REPO_PATHS` 指向该目录，然后从本地插件来源安装。

## 高清剧集网（云盘版）说明

`PthdtvCloud` 是独立插件，用于 STRM/云盘玩家：继续使用高清剧集网搜索，但本插件自己搜索到的资源会优先提交到 OpenList 离线下载（默认 `GuangYaPan`），成功后移动到待整理目录，由 MoviePilot 目录监控自动整理。PT 站点资源不会由云盘版接管，非本插件 own 的下载请求会交回 MoviePilot 原生流程。

- 启用前请先在 MoviePilot 中配置一个 `type=alist` 的 OpenList 存储实例，并确保 OpenList 为 v4.2.10+、已配置光鸭驱动与 `GuangYaPan` 离线下载工具。
- 需分别配置 OpenList 的「云添加临时目录」与「待整理目录」：临时目录不要让 MoviePilot 监控，待整理目录交给 MoviePilot 目录监控；两者不能相同或互相嵌套。
- 可选启用教父磁力站：填写域名与账号密码后，首次搜索会同时合并教父规范化结果；仅使用显式 media 映射与保守回退，强制过滤多季包/合集/续集/特殊版本/越界集号；教父失败不影响高清剧集网结果。
- 原版 `Pthdtv` 与云盘版 `PthdtvCloud` 功能重叠，建议二选一启用。原版保持不变。
