# 实验性插件 / Experimental plugins

中文在前，英文在后，内容相同。

Chinese first, then [English](#english), with the same content.

| 插件 / Plugin | 目标 / Target | 应用 / App |
| --- | --- | --- |
| [`grokbot`](grokbot/README.md) | `grokbot:desktop` | Grok Bot |
| [`doubao`](doubao/README.md) | `doubao:desktop` | 豆包工作 / Doubao Work |

## 中文

这些插件通过本机的调试端口操作一个桌面应用的窗口。它们依赖别人的界面，随时可能失效，所以不随 paihuo 安装：要用哪个，就自己装哪个。

**调试端口开着时，本机上的任何程序都能以已登录的账号操作那个应用。** 请用单独的账号，用完就退出应用。

**这样用，账号有被限制的可能。** 我们没有找到允许程序这样操作的条款：豆包的用户协议（2026-09-17 版，也管豆包工作）没有提到，Grok Bot 的还没有核对。

### 安装和更新

两件事用同一段命令。`NAME` 是 `grokbot` 或 `doubao`，`PAIHUO` 是 paihuo 的安装目录：

```bash
NAME=grokbot
PAIHUO=~/.paihuo
NEW=$(mktemp -d)
curl -fsSL https://github.com/Igloo302/paihuo/archive/main.tar.gz | tar -xz --strip-components=1 -C "$NEW"
mkdir -p "$PAIHUO/plugins"
[ -f "$NEW/experimental/$NAME/plugin.json" ] && rm -rf "$PAIHUO/plugins/${NAME:?}" && cp -R "$NEW/experimental/$NAME" "$PAIHUO/plugins/$NAME"
```

第一次安装时，再在 `~/.paihuo/plugins.json` 里加上它，只写你装了的那个。已经有别的插件时，加在它们后面，用逗号隔开。不用重启：

```json
[
  {"name": "grokbot", "permission": "work"},
  {"name": "doubao", "permission": "readonly"}
]
```

`paihuo scan` 会显示它的状态。`paihuo check-plugin ~/.paihuo/plugins/grokbot` 会真的试一下能不能开始：检查 `grokbot` 时，Grok Bot 没开就会被打开。两个都不会发任务。

如果 paihuo 就在你克隆的仓库里运行，先设好 `NAME`，再在仓库目录里运行：

```bash
mkdir -p plugins && rm -rf "plugins/${NAME:?}" && cp -R "experimental/$NAME" "plugins/$NAME"
```

请复制，不要做链接：`doubao` 按自己所在的位置找登录信息的目录。

### 要知道的

- `permission` 对这两个插件的意思不一样：
  - `grokbot`：把任务发给 bot 就是它要做的事，bot 之后做什么，插件管不了。写 `readonly` 也拦不住什么，所以直接写 `work`。
  - `doubao`：任务在云端电脑里运行，在那里用什么工具都不会停。写 `readonly` 时，豆包工作换到你的电脑上，或者用了工具却看不出在哪里运行，任务几秒之内就停下，判为失败；写 `work` 时，这样也不停。`readonly` 管不了它在云端做什么，也收不回停下之前已经做了的。
- 更新 paihuo 不会更新插件。要更新就再运行一次上面的命令；`doubao-profile/` 不受影响。
- 插件用 paihuo 服务的 `PATH` 里的 `python3` 运行，需要 3.9 或更新的版本。找不到时，`/start` 返回 502，`stderr` 里有 `No such file or directory: 'python3'`。这时把完整路径写进 `plugin.json` 的 `cmd`；每次更新之后要再写一次。
- 环境变量 `PAIHUO_EXPERIMENTAL` 对它们有效，写冒号前的名字，例如 `gemini,grokbot`。
- 要停用，就从 `plugins.json` 里删掉它。

### 和以前内置时有什么不同

- 以前登录过的不用重新登录，`GROKBOT_APP`、`GROKBOT_CDP_PORT`、`DOUBAO_APP`、`DOUBAO_CDP_PORT`、`DOUBAO_PROFILE` 照旧有效。
- 会话是 ACP 会话：`sid` 以 `acp-` 开头，`kind` 是 `acp`，和其他 ACP 会话一起最多 4 个。Grok Bot 一轮结束后是 `waiting_for_input`，不再是 `done`。
- 应用没装时，`/targets` 里仍有这个目标，`/start` 返回 502 `acp start failed`，原因在 `stderr`。
- Grok Bot 已经打开但没有调试端口，或 bot 的名字不对时，`/start` 也直接返回这个 502。Grok Bot 要先打开时，`/start` 会等它，最多 25 秒。
- 豆包工作在云端用工具时，任务不再停下；拿回来的是最后一个工具之后的文字。只有它换到你的电脑上，或者用了工具却看不出在哪里运行时才停，`permission` 写 `work` 时也不停。
- 时间上限默认还是 600 秒，现在可以用 `plugins.json` 里的 `timeout` 改。超时的结果是 `FAIL acp turn hard timeout after 600s`。
- `/health` 不再有 `grokbot` 和 `doubao`，它们算在 `plugins` 里。
- paihuo 意外退出时，正在写的回答也会停下。
- 以前的会话还能看，但 `/send` 返回 410，请新开一个。

## English

These plugins drive the window of a desktop app through a debug port of this computer. They depend on somebody else's window and may break at any time. So they are not installed with paihuo: install the one that you want to use.

**While a debug port is open, any program on this computer can act as the account that is signed in to that app.** Use a separate account, and quit the app when you are done.

**Your account may be restricted for such use.** We have found no terms that allow a program to work like this: the user agreement of Doubao (of 2026-09-17, also for Doubao Work) does not mention it, and those of Grok Bot have not been checked.

### Install and update

The same commands do both. `NAME` is `grokbot` or `doubao`, and `PAIHUO` is the folder that paihuo is installed in:

```bash
NAME=grokbot
PAIHUO=~/.paihuo
NEW=$(mktemp -d)
curl -fsSL https://github.com/Igloo302/paihuo/archive/main.tar.gz | tar -xz --strip-components=1 -C "$NEW"
mkdir -p "$PAIHUO/plugins"
[ -f "$NEW/experimental/$NAME/plugin.json" ] && rm -rf "$PAIHUO/plugins/${NAME:?}" && cp -R "$NEW/experimental/$NAME" "$PAIHUO/plugins/$NAME"
```

The first time, also list it in `~/.paihuo/plugins.json`: only the one that you have installed. If there are other plugins, add it after them, with a comma between. No restart is needed:

```json
[
  {"name": "grokbot", "permission": "work"},
  {"name": "doubao", "permission": "readonly"}
]
```

`paihuo scan` shows its state. `paihuo check-plugin ~/.paihuo/plugins/grokbot` really tries to begin: for `grokbot`, it opens Grok Bot if that is closed. Neither sends a task.

If paihuo runs in your clone of the repository, set `NAME` as above and run this in the clone:

```bash
mkdir -p plugins && rm -rf "plugins/${NAME:?}" && cp -R "experimental/$NAME" "plugins/$NAME"
```

Copy it, do not link it: `doubao` finds the folder with the sign-in by its own place.

### Good to know

- `permission` does not mean the same for the two:
  - `grokbot`: to send the task to the bot is what the plugin is for, and it has no say in what the bot does then. `readonly` would hold nothing back, so write `work`.
  - `doubao`: a task runs on the cloud computer, where the app may use any tool. With `readonly`, the task is stopped within a few seconds and fails if Doubao Work switches to your computer, or uses a tool and does not show where; with `work`, it goes on. `readonly` does not limit what the app does in the cloud, and does not undo what it did before it was stopped.
- An update of paihuo does not update the plugins. To update one, run the commands above again; `doubao-profile/` stays as it is.
- A plugin runs with the `python3` on the `PATH` of the paihuo service, which has to be 3.9 or newer. If there is none, `/start` returns 502 with `No such file or directory: 'python3'` in `stderr`. Then write the full path into `cmd` of its `plugin.json`, again after each update.
- The environment variable `PAIHUO_EXPERIMENTAL` counts for them, with the names before the colon, such as `gemini,grokbot`.
- To switch one off, delete its entry in `plugins.json`.

### What is different from when they were built in

- You stay signed in, and `GROKBOT_APP`, `GROKBOT_CDP_PORT`, `DOUBAO_APP`, `DOUBAO_CDP_PORT` and `DOUBAO_PROFILE` work as before.
- A session is an ACP session: its `sid` begins with `acp-`, its `kind` is `acp`, and there are at most 4 together with the other ACP sessions. After a turn, Grok Bot is `waiting_for_input`, no longer `done`.
- `/targets` lists the target even if the app is not installed; `/start` then returns 502 `acp start failed`, with the reason in `stderr`.
- If Grok Bot is open without its debug port, or has no bot of that name, `/start` itself returns that 502, too. If Grok Bot has to be opened first, `/start` waits for it, up to 25 seconds.
- Doubao Work may use its tools in the cloud, and the task goes on; the answer is the text after the last tool. It is stopped only if it switches to your computer, or uses a tool and does not show where, and not even then if `permission` is `work`.
- The time limit is 600 seconds as before, and `timeout` in `plugins.json` now changes it. At the limit the result is `FAIL acp turn hard timeout after 600s`.
- `/health` no longer has `grokbot` and `doubao`; they count in `plugins`.
- If paihuo dies, the answer that is being written stops too.
- Sessions from before can still be read, but `/send` returns 410: start a new one.
