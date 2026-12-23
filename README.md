# MoviePilot Plugins

个人 MoviePilot V3 插件仓库，按官方插件市场规范组织，支持在 MoviePilot「插件市场设置」中填写本仓库地址安装。

## 插件列表

| 插件 ID | 名称 | 说明 |
| --- | --- | --- |
| `Pthdtv` | 高清剧集网 | 接入高清剧集网（pthdtv）作为搜索来源，支持优先从该站下载，未命中时回退其它站点。 |

## 目录结构

```text
.
├── package.v3.json           # V3 插件市场索引
├── plugins.v3/
│   └── pthdtv/               # 高清剧集网插件源码
│       ├── __init__.py
│       ├── bt_site.py        # Discuz 登录/搜索/帖子/种子下载
│       ├── bt_torrent.py     # bencode 种子解析
│       └── README.md
├── icons/                    # 插件图标（可选）
└── tests/v3/
    └── pthdtv/test_plugin.py
```

## 使用方式

1. 将本仓库推送到 GitHub 的 `main` 分支。
2. 在 MoviePilot 的插件市场设置中把仓库地址加入 `PLUGIN_MARKET`（多个地址用英文逗号分隔）。
3. 刷新插件市场，安装并启用「高清剧集网」插件，填写站点地址、用户名、密码。
4. 在「设置 → 规则 → 下载规则」中把「站点优先级」放在第一位，并确保 PT 站点优先级 ≥ 1。

本地开发时可把仓库目录挂进容器，设置环境变量 `PLUGIN_LOCAL_REPO_PATHS` 指向该目录，然后从本地插件来源安装。
