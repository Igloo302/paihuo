# 实验性插件 / Experimental plugins

中文在前，英文在后，内容相同。

Chinese first, then [English](#english), with the same content.

| 插件 / Plugin | 目标 / Target | 应用 / App |
| --- | --- | --- |
| [`grokbot`](grokbot/README.md) | `grokbot:desktop` | Grok Bot |
| [`gemini`](gemini/README.md) | `gemini:web` | Chrome 里的 Gemini / Gemini in Chrome |
| [`doubao`](doubao/README.md) | `doubao:desktop` | 豆包工作 / Doubao Work |
| [`muse`](muse/README.md) | `muse:gadget` | Muse |

## 中文

`grokbot`、`gemini` 和 `doubao` 通过本机的调试端口操作一个桌面应用的窗口，或 Chrome 里的一个网页。`muse` 不一样：它不用调试端口，而是和 Muse 的服务配对，也从来没有内置过；它要做的准备见[它的说明](muse/README.md)。这些插件都依赖别人的界面或服务，随时可能失效，所以不随 paihuo 安装：要用哪个，就自己装哪个。

**调试端口开着时，本机上的任何程序都能以已登录的账号操作那个应用；Chrome 的话，是其中登录的所有网站。** 请用单独的账号，用完就退出应用。

### 安装和更新

两件事用同一段命令。`NAME` 是 `grokbot`、`gemini`、`doubao` 或 `muse`，`PAIHUO` 是 paihuo 的安装目录：

```bash
NAME=grokbot
PAIHUO=~/.paihuo
NEW=$(mktemp -d)
curl -fsSL https://github.com/Igloo302/paihuo/archive/main.tar.gz | tar -xz --strip-components=1 -C "$NEW"
mkdir -p "$PAIHUO/plugins"
[ -f "$NEW/experimental/$NAME/plugin.json" ] && rm -rf "$PAIHUO/plugins/${NAME:?}" && cp -R "$NEW/experimental/$NAME" "$PAIHUO/plugins/$NAME"
```

第一次安装时，再在 `~/.paihuo/plugins.json` 里加上它。已经有别的插件时，加在它们后面，用逗号隔开。不用重启：

```json
[
  {"name": "grokbot", "permission": "work"}
]
```

`paihuo scan` 会显示它的状态。`paihuo check-plugin ~/.paihuo/plugins/grokbot` 会真的试一下能不能开始：检查 `grokbot` 时，Grok Bot 没开就会被打开。两个都不会发任务。

如果 paihuo 就在你克隆的仓库里运行，先设好 `NAME`，再在仓库目录里运行：

```bash
mkdir -p plugins && rm -rf "plugins/${NAME:?}" && cp -R "experimental/$NAME" "plugins/$NAME"
```

请复制，不要做链接：`gemini` 和 `doubao` 按自己所在的位置找登录信息的目录。

### 要知道的

- 插件不会请求许可：把任务发给应用就是它要做的事。所以 `permission` 写 `readonly` 也拦不住什么，这里直接写 `work`。
- 更新 paihuo 不会更新插件。要更新就再运行一次上面的命令；`chrome-profile/` 和 `doubao-profile/` 不受影响。
- 插件用 paihuo 服务的 `PATH` 里的 `python3` 运行，需要 3.9 或更新的版本。找不到时，`/start` 返回 502，`stderr` 里有 `No such file or directory: 'python3'`。这时把完整路径写进 `plugin.json` 的 `cmd`；每次更新之后要再写一次。`muse` 用的是 `node`，每次更新之后还要再运行一次 `npm ci --ignore-scripts`。
- 环境变量 `PAIHUO_EXPERIMENTAL` 对它们有效，写冒号前的名字，例如 `gemini,grokbot`。
- 要停用，就从 `plugins.json` 里删掉它。

### 和以前内置时有什么不同

- 以前登录过的不用重新登录，以前的环境变量照旧有效，只有 `GEMINI_IMAGES_DIR` 不再影响任务：图片总是在 `logs/files/<sid>/` 里，不再是 `logs/images/<sid>/`。
- 会话是 ACP 会话：`sid` 以 `acp-` 开头，`kind` 是 `acp`，和其他 ACP 会话一起最多 4 个。Grok Bot 和 Gemini 一轮结束后是 `waiting_for_input`，不再是 `done`。
- 应用或 Chrome 没装时，`/targets` 里仍有这个目标，`/start` 返回 502 `acp start failed`，原因在 `stderr`。
- Grok Bot 已经打开但没有调试端口，或 bot 的名字不对时，`/start` 也直接返回这个 502。Grok Bot 要先打开时，`/start` 会等它，最多 25 秒。
- 时间上限默认还是 600 秒，现在可以用 `plugins.json` 里的 `timeout` 改。超时的结果是 `FAIL acp turn hard timeout after 600s`。
- `/health` 不再有 `grokbot`、`gemini` 和 `doubao`，它们算在 `plugins` 里。`/targets` 不再有 `experimental`，插件的状态在 `plugins` 里。
- paihuo 意外退出时，正在写的回答也会停下。
- 以前的会话还能看，但 `/send` 返回 410，请新开一个。

## English

`grokbot`, `gemini` and `doubao` drive the window of a desktop app, or a page in Chrome, through a debug port of this computer. `muse` is different: it uses no debug port but is paired with Muse's service, and it was never built in; [its README](muse/README.md) says how to prepare it. All of them depend on somebody else's window or service and may break at any time. So they are not installed with paihuo: install the one that you want to use.

**While a debug port is open, any program on this computer can act as the account that is signed in to that app; with Chrome, that is every site you are signed in to there.** Use a separate account, and quit the app when you are done.

### Install and update

The same commands do both. `NAME` is `grokbot`, `gemini`, `doubao` or `muse`, and `PAIHUO` is the folder that paihuo is installed in:

```bash
NAME=grokbot
PAIHUO=~/.paihuo
NEW=$(mktemp -d)
curl -fsSL https://github.com/Igloo302/paihuo/archive/main.tar.gz | tar -xz --strip-components=1 -C "$NEW"
mkdir -p "$PAIHUO/plugins"
[ -f "$NEW/experimental/$NAME/plugin.json" ] && rm -rf "$PAIHUO/plugins/${NAME:?}" && cp -R "$NEW/experimental/$NAME" "$PAIHUO/plugins/$NAME"
```

The first time, also list it in `~/.paihuo/plugins.json`. If there are other plugins, add it after them, with a comma between. No restart is needed:

```json
[
  {"name": "grokbot", "permission": "work"}
]
```

`paihuo scan` shows its state. `paihuo check-plugin ~/.paihuo/plugins/grokbot` really tries to begin: for `grokbot`, it opens Grok Bot if that is closed. Neither sends a task.

If paihuo runs in your clone of the repository, set `NAME` as above and run this in the clone:

```bash
mkdir -p plugins && rm -rf "plugins/${NAME:?}" && cp -R "experimental/$NAME" "plugins/$NAME"
```

Copy it, do not link it: `gemini` and `doubao` find the folder with the sign-in by their own place.

### Good to know

- The plugins never ask for a permission: to send the task to the app is what they are for. So `"permission": "readonly"` would not hold them back, and the example says `work`.
- An update of paihuo does not update the plugins. To update one, run the commands above again; `chrome-profile/` and `doubao-profile/` stay as they are.
- A plugin runs with the `python3` on the `PATH` of the paihuo service, which has to be 3.9 or newer. If there is none, `/start` returns 502 with `No such file or directory: 'python3'` in `stderr`. Then write the full path into `cmd` of its `plugin.json`, again after each update. `muse` runs with `node`, and also needs `npm ci --ignore-scripts` again after each update.
- The environment variable `PAIHUO_EXPERIMENTAL` counts for them, with the names before the colon, such as `gemini,grokbot`.
- To switch one off, delete its entry in `plugins.json`.

### What is different from when they were built in

- You stay signed in, and the environment variables work as before. Only `GEMINI_IMAGES_DIR` no longer counts for a task: the pictures are always in `logs/files/<sid>/`, no longer in `logs/images/<sid>/`.
- A session is an ACP session: its `sid` begins with `acp-`, its `kind` is `acp`, and there are at most 4 together with the other ACP sessions. After a turn, Grok Bot and Gemini are `waiting_for_input`, no longer `done`.
- `/targets` lists the target even if the app or Chrome is not installed; `/start` then returns 502 `acp start failed`, with the reason in `stderr`.
- If Grok Bot is open without its debug port, or has no bot of that name, `/start` itself returns that 502, too. If Grok Bot has to be opened first, `/start` waits for it, up to 25 seconds.
- The time limit is 600 seconds as before, and `timeout` in `plugins.json` now changes it. At the limit the result is `FAIL acp turn hard timeout after 600s`.
- `/health` no longer has `grokbot`, `gemini` and `doubao`; they count in `plugins`. `/targets` no longer has `experimental`; the state of each plugin is in `plugins`.
- If paihuo dies, the answer that is being written stops too.
- Sessions from before can still be read, but `/send` returns 410: start a new one.
