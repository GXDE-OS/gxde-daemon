# GXDE Daemon

GXDE 桌面环境的插件化 D-Bus 服务管理器。支持运行时发现插件——外部应用只需安装文件到约定目录即可接入。

## 架构

```
gxde-daemon/
├── plugins/                    # 各插件独立目录（构建时）
├── assets/
│   └── plugins/                # 插件 manifest（安装到 /usr/share/gxde-daemon/plugins/）
├── libexec/gxde-daemon/        # 非插件辅助脚本
└── debian/                     # Debian 打包
```

**安装后**，gxde-daemon-manager 通过扫描以下目录发现插件：

| 扫描路径                           | 内容               |
| ---------------------------------- | ------------------ |
| `/usr/share/gxde-daemon/plugins/`  | 插件 manifest JSON |
| `/usr/libexec/gxde-daemon/<name>/` | 插件可执行文件     |

---

## 目录规范

| 安装路径                             | 用途                              |
| ------------------------------------ | --------------------------------- |
| `/usr/libexec/gxde-daemon/<name>/`   | 插件可执行文件及内部模块          |
| `/usr/share/dbus-1/services/`        | 会话 D-Bus service 文件           |
| `/usr/share/dbus-1/system-services/` | 系统 D-Bus service 文件           |
| `/etc/dbus-1/system.d/`              | D-Bus 安全策略（system bus 插件） |
| `/etc/systemd/system/`               | systemd 单元                      |
| `/usr/share/gxde-daemon/<name>/`     | 插件私有资源（assets）            |
| `/usr/share/gxde-daemon/plugins/`    | 插件 manifest（JSON）             |

---

## D-Bus 命名规范

- 使用 `top.gxde.*` 作为 D-Bus bus name 前缀
- `com.deepin.*` 保持不动（历史兼容）
- 为已有 `com.gxde.daemon.*` 接口提供兼容路径：每个 daemon 同时注册 `top.gxde.*` 和 `com.gxde.daemon.*` 两个 bus name，并同时提供对应的 `.service` 文件

---

## 外部应用如何以插件形式安装

外部应用无需修改 gxde-daemon 源码，只需在 deb 包中安装 **3 个文件** 即可自动被 gxde-daemon 识别：

### 1. D-Bus service 文件

放入 `/usr/share/dbus-1/services/`（会话）或 `/usr/share/dbus-1/system-services/`（系统）

```
[D-BUS Service]
Name=top.gxde.xxx
Exec=/usr/libexec/gxde-daemon/<your-plugin>/<your-executable>
```

D-Bus 会在首次调用该 bus name 时自动启动对应可执行文件。**无需注册、无需重启**。

### 2. 可执行文件

放入 `/usr/libexec/gxde-daemon/<your-plugin>/`

可以是任意语言（Python、C、Shell 等）。启动后在代码中注册 D-Bus 接口：

```python
import pydbus
bus = pydbus.SessionBus()
instance = MyService()
bus.publish("top.gxde.xxx", instance)
loop.run()
```

### 3. 插件 manifest

放入 `/usr/share/gxde-daemon/plugins/<your-plugin>.json`

```json
{
    "name": "my-audio-control",
    "description": "系统音量控制",
    "version": "1.0",
    "bus_names": ["top.gxde.audio"],
    "exec": "/usr/libexec/gxde-daemon/my-audio-control/gxde-audio-control",
    "maintainer": "gxde-control-center"
}
```

安装完成后，通过 D-Bus 即可查询：

```bash
dbus-send --session --dest=top.gxde.daemon.manager \
    --print-reply /top/gxde/daemon/manager \
    top.gxde.daemon.manager.ListPlugins
```

### 完整示例：控制中心添加音量插件

`gxde-control-center` 的 `debian/install`：

```
# D-Bus service 文件
misc/dbus/top.gxde.audio.service    usr/share/dbus-1/services/
# 可执行文件
libexec/gxde-audio-control          usr/libexec/gxde-daemon/audio-control/
# 插件 manifest
misc/plugins/audio-control.json     usr/share/gxde-daemon/plugins/
```

安装后即可通过 `top.gxde.audio` 调用音量接口，`gxde-daemon-manager` 的 `ListPlugins()` 会自动发现。

### 与 gxde-daemon 内置插件的区别

|               | 内置插件（本仓库）           | 外部插件              |
| ------------- | ---------------------------- | --------------------- |
| manifest 来源 | `assets/plugins/` → 打包安装 | 各自 deb 安装到同目录 |
| 可执行文件    | `plugins/<name>/` → 打包安装 | 各自 deb 安装到同目录 |
| service 文件  | 内置                         | 各自提供              |
| 运行时发现    | gxde-daemon-manager 统一扫描 | 同一机制              |

---

## 在 gxde-daemon 仓库内新增插件

1. 在 `plugins/` 下创建 `<plugin-name>/` 目录
2. 编写可执行文件，命名为 `gxde-<plugin>`
3. 编写 D-Bus service 文件
4. 在 `assets/plugins/` 下创建 manifest JSON
5. 在 `debian/install` 中添加安装映射

---

## 插件管理器 D-Bus 接口

`top.gxde.daemon.manager` 提供：

| 方法            | 返回值                     | 说明                     |
| --------------- | -------------------------- | ------------------------ |
| `ListPlugins()` | `a{sv}` → `{name: {info}}` | 列出所有已安装插件及详情 |
| `GetPlugin(s)`  | `a{sv}`                    | 查询单个插件             |
| `Rescan()`      | —                          | 强制重新扫描插件目录     |

---

## 现有插件列表

| 插件              | Bus Name（新）               | Bus Name（兼容）                          | 类型    |
| ----------------- | ---------------------------- | ----------------------------------------- | ------- |
| daemon-manager    | `top.gxde.daemon.manager`    | —                                         | Session |
| ai-speaker        | `top.gxde.ai.speaker`        | `com.gxde.daemon.ai.speaker`              | Session |
| ai-translate      | `top.gxde.ai.translate`      | `com.gxde.daemon.ai.translate`            | Session |
| autostart-manager | `top.gxde.autostart.manager` | `com.gxde.daemon.autostart.manager.slimy` | Session |
| corneredge        | `top.gxde.corneredge`        | `com.gxde.daemon.corneredge`              | Session |
| personalization   | `top.gxde.personalization`   | `com.gxde.daemon.personalization`         | Session |
| system-info       | `top.gxde.system.info`       | `com.gxde.daemon.system.info`             | Session |
| system-update     | `top.gxde.system.update`     | `com.gxde.daemon.system.update`           | Session |
| power             | `top.gxde.power`             | `com.gxde.daemon.power`                   | System  |
| fake-license      | `com.deepin.license`         | —                                         | System  |
| dock              | `top.gxde.daemon.dock`              | —   | Session |
| wallpaper-slideshow | —                          | —                                         | Session |

### wallpaper-slideshow 插件

`wallpaper-slideshow` 是无可执行 D-Bus 名的会话调度插件（manifest：
`manifests/wallpaper-slideshow.json`），由 `gxde-daemon-manager` 在登录会话监督启动，
可执行文件为 `/usr/libexec/gxde-daemon/wallpaper-slideshow/gxde-wallpaper-slideshow`。
它读取 `gxde-wallpaper-chooser` 的配置并负责高级壁纸轮播调度：

- 配置目录 `$XDG_CONFIG_HOME/GXDE/gxde-wallpaper-chooser/`（默认 `~/.config`）：
  - `slideshow.json`：`{"version":1,"source":"all|system|custom|category:<name>|dir:<abs-path>","order":"random|sequential|reverse","lockFollow":false}`；缺省/非法回退 `all` / `random` / `false`。
  - `categories.json` / `folders.json`：与 chooser 相同的格式。
  - `slideshow-state.json`：插件写入的轮播状态（`version/source/order/last_change/last_file/showed`），原子写入；`source`/`order` 与配置不一致时重置 `showed`/`last_file`。
- 轮播池（图片与视频混合，按 GIO 内容类型校验、canonical 路径去重并升序排序）：
  `all`（系统壁纸目录 + 自定义壁纸库 + 全部分类 + 全部文件夹来源）、
  `system`（`/usr/share/wallpapers/deepin`、`/usr/share/wallpapers/gxde`）、
  `custom`（`$XDG_CONFIG_HOME/deepin/dde-daemon/appearance/custom-wallpapers`）、
  `category:<name>`、`dir:<abs-path>`。解析时过滤不存在、不可读、非普通文件、扩展名
  不支持或 GIO 内容类型非 `image/*`/`video/*` 的条目（伪扩展名/损坏文件），不删除任何
  用户文件；缺失/空池时记录告警并进入下方「全部失效回退链」，不切换用户池内文件、不改
  轮播状态。与 chooser 的保留目录规则对齐：`folders.json`、分类里的目录以及 `dir:`
  来源若等于/位于系统壁纸根、自定义壁纸库，或等于/位于保护锚点（`$HOME`、
  `$HOME/.config`、当前 `XDG_CONFIG_HOME`/`XDG_DATA_HOME`）及这些根/锚点的祖先
  （如 `/`、`/usr/share`），一律跳过并限频告警，避免旧数据触发全盘遍历；`all` 不再经
  folders/categories 重复扫描这些目录（`system`/`custom` 仍按原逻辑显式扫描）。分类/
  文件夹列表中**显式指定的单个文件路径**（即使在系统/自定义目录内）仍按文件收录，不递归。
- 播放顺序：`sequential`（升序回绕）、`reverse`（降序回绕）、`random`（一轮内不重复，
  全部展示后重置 `showed` 并尽量避免与上一张立即重复）。
- 间隔策略：GSettings `com.deepin.dde.appearance` 的 `wallpaper-slideshow`
  （`""` 关闭 / 秒数 / `login` / `wakeup`）；配置变化经 `Gio.FileMonitor` 防抖热重载，
  源/序变化重置状态并重排定时器。
- 切换路径（优先不落库的 transient 方法，避免轮播把图片/视频拷入自定义壁纸库）：
  - 静态图片：先尽力 `SetDynamicWallpaperTransient("")` 停视频（方法不存在/失败时回退
    `SetDynamicWallpaper("")`），再调用桌面面板 `SetWallpaperTransient(path)`；
  - 视频：调用桌面面板 `SetDynamicWallpaperTransient(path)`；
  - 回退：`SetWallpaperTransient` 失败/不存在时回退 deepin-daemon
    `com.deepin.daemon.Appearance.Set("background", file:// URI)`，再失败则写 GSettings
    `background-uris[0]`（保留其它工作区；不再回退到会无限拷贝的面板 `SetWallpaper`）；
    `SetDynamicWallpaperTransient` 失败/不存在时回退面板 `SetDynamicWallpaper(path)`
    （旧面板会拷贝入库，插件记录 warning）。视频由面板自行处理异步解码失败回退；插件只按
    面板返回值/错误判定成败，不额外等待播放状态。
- 失效项与失败回退：单次应用失败（解析后文件消失、面板返回 `false`、D-Bus 错误等）不会
  卡住或无限重试，而是继续尝试本轮下一个候选，最多尝试池大小（`len(pool)`）次。
  顺序/倒序推进 `last_file` 跳过失败项；随机把失败项记入 `showed` 避免本轮反复；成功项
  按契约写入 `slideshow-state.json`。若本轮全部失败，则记录错误（限频）、保持/恢复原
  状态并进入「全部失效回退链」；后续池解析会自然过滤仍无效的文件。
- 全部失效回退链（一次切换尝试全部失败或空池时触发，不修改 `last_file`/`showed` 等轮播
  进度，文件恢复后继续原播放列表；池告警与回退日志限频约 60 秒，避免每 tick 刷屏）：
  1. 先尝试默认壁纸 `/usr/share/backgrounds/default_background.jpg`（兼容
     `/usr/share/wallpapers/deepin/desktop.jpg`），校验为有效图片后走静态 apply
     （transient 优先），成功即停；
  2. 默认均失效时，按 canonical 路径升序枚举自带壁纸目录
     `/usr/share/wallpapers`、`/usr/local/share/wallpapers`、
     `/usr/share/backgrounds`、`/usr/local/share/backgrounds` 以及 XDG data 目录下的
     `wallpapers`/`backgrounds`（仅有效图片），逐个尝试 apply，首个成功即停；
  3. 仍全部失败时，在 `$XDG_CACHE_HOME/GXDE/gxde-wallpaper-slideshow/fallback-black.png`
     （默认 `~/.cache/...`，目录自动创建，原子写/损坏可重生成）生成 1x1 纯黑 PNG 并走
     静态 apply（transient 优先）；若 apply 也失败仅记录错误日志。
- 手动设置壁纸交互：插件监听 GSettings `background-uris` 变化（手动静态图）与
  `dynamicWallpaper` 文件变化（手动视频）。写入方（桌面面板/chooser/FileUtils）实际写
  `$HOME/.config/GXDE/dde-file-manager/dynamicWallpaper`；插件兼容 XDG 重定向，同时
  监听 `$HOME/.config/.../dynamicWallpaper` 与
  `$XDG_CONFIG_HOME/GXDE/dde-file-manager/dynamicWallpaper`（去重；两处都存在时取有效
  且配置较新的视频；目录不存在会自动创建，以便未来创建文件也能捕获；显式
  `GXDE_WALLPAPER_SLIDESHOW_DYNAMIC_WALLPAPER_FILE` 仍优先）。自身 apply 引起的
  事件通过「切换进行中 + 约 2s 抑制窗口」排除；视频另保留约 5s 的自身路径 TTL（可配）
  以覆盖面板异步写 `dynamicWallpaper`，TTL 到期后同路径手动变更同样会被识别；图片不
  做永久路径拉黑，抑制窗口结束后手动重选此前播放过的图片会被识别为手动变更。
  检测到外部手动设置后，读取当前实际壁纸（`dynamicWallpaper` 存在有效视频则视频，否则
  `background-uris[0]`）。**方案 A 自动加入**（仅轮播开启，即策略为秒数/login/wakeup）：
  - 来源 `category:<name>`：优先采用原始路径标记中的原始文件路径（需与当前壁纸内容
    一致，否则回退当前路径），直接加入该分类并原子写 `categories.json`；分类/池中已有
    同路径，或存在同文件名+同大小+同 MD5 的条目时不重复加入；同名不同内容保留两者、
    绝不替换已有文件；分类目录或当前池已包含该文件时视为已在池中。
  - 来源 `dir:<folder>`：原文件本来就在目标文件夹内（含子目录）时不操作；外部文件
    < 100 MiB 复制一份进文件夹（自包含）；>= 100 MiB 在文件夹内建立指向**原始文件**
    的软链接（不复制大文件，绝不链接 `custom-wallpapers` 缓存；缓存文件 >=100 MiB 时
    跳过并告警）；重名依次加 ` (1)`、` (2)` 等后缀，按「文件名+大小→MD5」去重，绝不
    覆盖已有不同内容文件；复制/链接失败只告警、不阻断手动壁纸与计时。
  - 来源 `all`/`system`/`custom` 或轮播关闭：不自动加入（`all`/`custom` 下手动小文件
    已在 `custom-wallpapers` 中自然入池）。不自动创建「未命名分类」；分类仍由用户
    新建/重命名/删除；已打开的 chooser 窗口可能需重新打开才能看到插件新增的分类/
    文件夹条目（配置已写盘）。
  - 自动加入成功或已存在后，用实际加入/已有的池内 canonical 路径更新轮播状态
    （`sequential`/`reverse` 更新 `last_file`，`random` 加入 `showed` 并更新
    `last_file`）再重排计时；加入失败/跳过则回退原逻辑（当前路径在池内则更新状态，
    否则只重排计时）。轮播不停止，下次触发按播放列表继续/覆盖。
  - 原始路径标记：chooser/panel/FileUtils 手动设置桌面壁纸时写
    `$HOME/.config/GXDE/dde-file-manager/lastWallpaperSource.json`（JSON：
    `version/path/kind/updated`；锁屏/纯色/transient 不写）；插件同时兼容读取
    `$XDG_CONFIG_HOME` 下的同名文件，显式
    `GXDE_WALLPAPER_SLIDESHOW_MANUAL_SOURCE_FILE` 优先。只有标记路径存在、类型与当前
    一致且内容与当前壁纸匹配（同 canonical 或同大小+MD5）才采用，否则回退当前路径；
    标记不写入 `custom-wallpapers`、不参与 retention。
  - 注意：手动设置与当前壁纸**完全相同**时 GSettings/文件可能不产生变化事件，因此不会
    触发手动处理；切换/自应用抑制窗口内的手动设置也可能被忽略。
- **锁屏跟随轮播（`lockFollow`，默认关）**：开启后，轮播（以及手动设置桌面图片/视频、
  插件启动/开关打开时的当前壁纸、全部失效回退中的静态图）会把锁屏媒体同步为当前
  图片或视频，优先调用 gxde-lock 2.x 的 `top.gxde.Lock.SetLockWallpaperOverride`
  （图片保存到 `~/.local/share/gxde-lock/lock-wallpaper-override`；图片/视频都会在
  `~/.local/share/gxde-lock/lock-wallpaper-media.json` 记录媒体路径与类型；只有图片
  会转发到 gxdm 登录界面）。图片不可用/调用失败时可回退
  `top.gxde.DisplayManager`；视频绝不回退 gxdm。
  - **视频跟随不复制大文件**：gxde-lock 直接从原视频路径播放并只写媒体记录，插件不会
    对视频做整文件哈希，只记录轻量 stat 指纹；手动锁屏检测比对记录的媒体路径/类型。
  - **手动设置锁屏壁纸会关闭跟随**：插件监听
    `~/.local/share/gxde-lock/lock-wallpaper-override` 与
    `lock-wallpaper-media.json` 变化，并在每次切换前/同步前比对上次同步记录：图片
    保持对覆盖图内容的 MD5 比对，视频比对媒体路径/类型；发现记录不一致、视频记录被
    清除或覆盖图被删除即把 `slideshow.json` 的 `lockFollow` 写回 `false`、清除跟随
    记录并保留手动锁屏媒体。chooser 手动设置锁屏时也会立即把 `lockFollow` 置为
    `false`。旧 gxdm-only 回退路径的覆盖文件用户不可读，该环境无法检测手动锁屏变更。
  - 关闭跟随：停止同步并删除跟随记录，锁屏保持当前媒体不动；重新开启会立即用当前
    桌面图片或视频覆盖锁屏。
  - 跟随记录保存在 `$XDG_CONFIG_HOME/GXDE/gxde-wallpaper-chooser/lock-follow-state.json`
    （`kind/image/media/synced_hash/via/updated`，兼容旧的 `image/synced_hash` 字段；
    插件内部用），不写入 `slideshow-state.json`；切换 `lockFollow` 不会重置
    `last_file`/`showed` 或重排定时器。
  - 图片锁屏跟随由 gxde-lock 转发给 gxdm，登录界面静态壁纸会跟随图片；视频只在已
    登录会话的锁屏显示，gxdm 继续使用静态回退图，不播放视频、不在登录前轮换。
- 100MiB 规则：插件自身不拷贝任何壁纸/视频文件；静态切换优先 `SetWallpaperTransient`，
  回退 `Appearance.Set` 的 Prepare 仅保留少量上限；`fallback-black.png` 只写入缓存目录
  并走 transient，不进 `custom-wallpapers`。`>=100MiB` 文件不复制到
  `custom-wallpapers`、直接引用原文件由桌面面板/chooser/daemon 实现；方案 A 复制进
  `dir:` 文件夹时同样以 100 MiB 为界：`<100MiB` 复制、`>=100MiB` 软链接，且缓存文件
  绝不作为链接目标。
- 测试/调试：`GXDE_WALLPAPER_SLIDESHOW_DRY_RUN=1` 只选片并持久化状态、不实际切换；
  `GXDE_WALLPAPER_SLIDESHOW_CONFIG_DIR`（配置目录）、`..._POLICY`（策略覆盖）、
  `..._RUNTIME_DIR`（login marker 目录）、`..._CUSTOM_WALLPAPERS_DIR`、
  `..._SYSTEM_DIRS`、`..._DEFAULT_WALLPAPERS`、`..._BUILTIN_DIRS`、`..._CACHE_DIR`、
  `..._DYNAMIC_WALLPAPER_FILE`、`..._MANUAL_SOURCE_FILE`、
  `..._LOCK_OVERRIDE_FILE`、`..._VIDEO_EVENT_TTL_MS` 等环境变量便于隔离集成测试；单元测试见
  `plugins/wallpaper-slideshow/test_wallpaper_slideshow.py`。
