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

**这样用，账号有被限制的可能。** 我们没有找到允许程序这样操作的条款：豆包的用户协议（2026-09-17 版，也管豆包工作）没有提到，Grok Bot 的还没有核对。Gemini 的风险更具体：Google 的[条款](https://policies.google.com/terms)（2026-07-30 起生效，我们在 2026-12-25 看过）禁止违反 robots.txt 等规则的自动访问，而 Gemini 的 [robots.txt](https://gemini.google.com/robots.txt) 不允许访问 `/app/`，对话就在那里。用户自己运行的程序算不算在内，条款没有说清楚。最坏的情况是 Google 关掉整个 Google 账号，不只是 Gemini，所以请用单独的 Google 账号。这些不是法律意见。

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

第一次安装时，再在 `~/.paihuo/plugins.json` 里加上它，只写你装了的那个。已经有别的插件时，加在它们后面，用逗号隔开。不用重启：

```json
[
  {"name": "grokbot", "permission": "work"},
  {"name": "gemini", "permission": "work"},
  {"name": "doubao", "permission": "readonly"}
]
```

`paihuo scan` 会显示它的状态。`paihuo check-plugin ~/.paihuo/plugins/grokbot` 会真的试一下能不能开始：检查 `grokbot` 时，Grok Bot 没开就会被打开。两个都不会发任务。

如果 paihuo 就在你克隆的仓库里运行，先设好 `NAME`，再在仓库目录里运行：

```bash
mkdir -p plugins && rm -rf "plugins/${NAME:?}" && cp -R "experimental/$NAME" "plugins/$NAME"
```

请复制，不要做链接：`gemini` 和 `doubao` 按自己所在的位置找登录信息的目录。

### 要知道的

- `permission` 对它们的意思不一样：
  - `grokbot`：把任务发给 bot 就是它要做的事，bot 之后做什么，插件管不了。写 `readonly` 也拦不住什么，所以直接写 `work`。
  - `gemini`：也写 `work`。它不动你电脑上的文件，但你在 Gemini 里连接了的应用（例如邮箱），Gemini 用不用，插件管不了。
  - `doubao`：任务在云端电脑里运行，在那里用什么工具都不会停。写 `readonly` 时，豆包工作换到你的电脑上，或者用了工具却看不出在哪里运行，任务几秒之内就停下，判为失败；写 `work` 时，这样也不停。`readonly` 管不了它在云端做什么，也收不回停下之前已经做了的。
- 更新 paihuo 不会更新插件。要更新就再运行一次上面的命令；`chrome-profile/` 和 `doubao-profile/` 不受影响。
- 插件用 paihuo 服务的 `PATH` 里的 `python3` 运行，需要 3.9 或更新的版本。找不到时，`/start` 返回 502，`stderr` 里有 `No such file or directory: 'python3'`。这时把完整路径写进 `plugin.json` 的 `cmd`；每次更新之后要再写一次。`muse` 用的是 `node`，每次更新之后还要再运行一次 `npm ci --ignore-scripts`。
- 环境变量 `PAIHUO_EXPERIMENTAL` 对它们有效，写冒号前的名字，例如 `gemini,grokbot`。
- 要停用，就从 `plugins.json` 里删掉它。

### 和以前内置时有什么不同

- 以前登录过的不用重新登录，以前的环境变量照旧有效，Gemini 的这四个除外：`GEMINI_IMAGES_DIR` 不再影响任务，图片总是在 `logs/files/<sid>/` 里，不再是 `logs/images/<sid>/`；`GEMINI_MAX_TABS` 和 `GEMINI_TAB_IDLE_SEC` 不再有用；`GEMINI_IDLE_CLOSE_BROWSER_SEC` 的默认值现在是 `870`，设成比 900 大得多的数，例如以前的默认值 `1800`，Chrome 就从不自己关。
- 会话是 ACP 会话：`sid` 以 `acp-` 开头，`kind` 是 `acp`，和其他 ACP 会话一起最多 4 个。Grok Bot 和 Gemini 一轮结束后是 `waiting_for_input`，不再是 `done`。
- 应用或 Chrome 没装时，`/targets` 里仍有这个目标，`/start` 返回 502 `acp start failed`，原因在 `stderr`。
- Grok Bot 已经打开但没有调试端口，或 bot 的名字不对时，`/start` 也直接返回这个 502。Grok Bot 要先打开时，`/start` 会等它，最多 25 秒。
- Gemini 的标签页在会话的进程结束时关掉，`/send` 会再打开那段对话。以前空闲 5 分钟才关，最多留 3 个。任务打开的 Chrome 什么时候关，见 [gemini](gemini/README.md)。
- 豆包工作在云端用工具时，任务不再停下；拿回来的是最后一个工具之后的文字。只有它换到你的电脑上，或者用了工具却看不出在哪里运行时才停，`permission` 写 `work` 时也不停。
- 时间上限默认还是 600 秒，现在可以用 `plugins.json` 里的 `timeout` 改。超时的结果是 `FAIL acp turn hard timeout after 600s`。
- `/health` 不再有 `grokbot`、`gemini` 和 `doubao`，它们算在 `plugins` 里。`/targets` 不再有 `experimental`，插件的状态在 `plugins` 里。
- paihuo 意外退出时，正在写的回答也会停下。
- 以前的会话还能看，但 `/send` 返回 410，请新开一个。

## English

`grokbot`, `gemini` and `doubao` drive the window of a desktop app, or a page in Chrome, through a debug port of this computer. `muse` is different: it uses no debug port but is paired with Muse's service, and it was never built in; [its README](muse/README.md) says how to prepare it. All of them depend on somebody else's window or service and may break at any time. So they are not installed with paihuo: install the one that you want to use.

**While a debug port is open, any program on this computer can act as the account that is signed in to that app; with Chrome, that is every site you are signed in to there.** Use a separate account, and quit the app when you are done.

**Your account may be restricted for such use.** We have found no terms that allow a program to work like this: the user agreement of Doubao (of 2026-09-17, also for Doubao Work) does not mention it, and those of Grok Bot have not been checked. For Gemini the risk is more definite: the [terms of Google](https://policies.google.com/terms) (in force since 2026-07-30, read on 2026-12-25) forbid automated access that breaks rules such as robots.txt, and the [robots.txt](https://gemini.google.com/robots.txt) of Gemini disallows `/app/`, where the conversations are. Whether that covers a program that you run for yourself is not clear. In the worst case, Google closes the whole Google account, not only Gemini, so use a separate Google account. This is not legal advice.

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

The first time, also list it in `~/.paihuo/plugins.json`: only the one that you have installed. If there are other plugins, add it after them, with a comma between. No restart is needed:

```json
[
  {"name": "grokbot", "permission": "work"},
  {"name": "gemini", "permission": "work"},
  {"name": "doubao", "permission": "readonly"}
]
```

`paihuo scan` shows its state. `paihuo check-plugin ~/.paihuo/plugins/grokbot` really tries to begin: for `grokbot`, it opens Grok Bot if that is closed. Neither sends a task.

If paihuo runs in your clone of the repository, set `NAME` as above and run this in the clone:

```bash
mkdir -p plugins && rm -rf "plugins/${NAME:?}" && cp -R "experimental/$NAME" "plugins/$NAME"
```

Copy it, do not link it: `gemini` and `doubao` find the folder with the sign-in by their own place.

### Good to know

- `permission` does not mean the same for all of them:
  - `grokbot`: to send the task to the bot is what the plugin is for, and it has no say in what the bot does then. `readonly` would hold nothing back, so write `work`.
  - `gemini`: write `work`, too. It does not touch the files of your computer, but it has no say in whether Gemini uses the apps that you have connected there, such as your mail.
  - `doubao`: a task runs on the cloud computer, where the app may use any tool. With `readonly`, the task is stopped within a few seconds and fails if Doubao Work switches to your computer, or uses a tool and does not show where; with `work`, it goes on. `readonly` does not limit what the app does in the cloud, and does not undo what it did before it was stopped.
- An update of paihuo does not update the plugins. To update one, run the commands above again; `chrome-profile/` and `doubao-profile/` stay as they are.
- A plugin runs with the `python3` on the `PATH` of the paihuo service, which has to be 3.9 or newer. If there is none, `/start` returns 502 with `No such file or directory: 'python3'` in `stderr`. Then write the full path into `cmd` of its `plugin.json`, again after each update. `muse` runs with `node`, and also needs `npm ci --ignore-scripts` again after each update.
- The environment variable `PAIHUO_EXPERIMENTAL` counts for them, with the names before the colon, such as `gemini,grokbot`.
- To switch one off, delete its entry in `plugins.json`.

### What is different from when they were built in

- You stay signed in, and the environment variables work as before, except for four of Gemini. `GEMINI_IMAGES_DIR` no longer counts for a task: the pictures are always in `logs/files/<sid>/`, no longer in `logs/images/<sid>/`. `GEMINI_MAX_TABS` and `GEMINI_TAB_IDLE_SEC` no longer count at all. `GEMINI_IDLE_CLOSE_BROWSER_SEC` is now `870` by default; with much more than 900, such as the earlier default `1800`, Chrome is never closed by itself.
- A session is an ACP session: its `sid` begins with `acp-`, its `kind` is `acp`, and there are at most 4 together with the other ACP sessions. After a turn, Grok Bot and Gemini are `waiting_for_input`, no longer `done`.
- `/targets` lists the target even if the app or Chrome is not installed; `/start` then returns 502 `acp start failed`, with the reason in `stderr`.
- If Grok Bot is open without its debug port, or has no bot of that name, `/start` itself returns that 502, too. If Grok Bot has to be opened first, `/start` waits for it, up to 25 seconds.
- The tab of Gemini is closed when the process of its session ends, and `/send` opens the conversation again. Before, it was closed after 5 minutes, and up to 3 stayed. When the Chrome that a task has opened is closed: see [gemini](gemini/README.md).
- Doubao Work may use its tools in the cloud, and the task goes on; the answer is the text after the last tool. It is stopped only if it switches to your computer, or uses a tool and does not show where, and not even then if `permission` is `work`.
- The time limit is 600 seconds as before, and `timeout` in `plugins.json` now changes it. At the limit the result is `FAIL acp turn hard timeout after 600s`.
- `/health` no longer has `grokbot`, `gemini` and `doubao`; they count in `plugins`. `/targets` no longer has `experimental`; the state of each plugin is in `plugins`.
- If paihuo dies, the answer that is being written stops too.
- Sessions from before can still be read, but `/send` returns 410: start a new one.
