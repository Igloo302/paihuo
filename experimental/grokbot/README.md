# grokbot

`grokbot:desktop` 把任务交给 Grok Bot 桌面端里的一个 bot。实验性：Grok Bot 的界面一改，它就可能失效。安装见 [experimental](../README.md)。

`grokbot:desktop` gives a task to a bot in the Grok Bot desktop app. It is experimental: a change of the app may break it. To install it, see [experimental](../README.md).

- `/start` 里用 `model` 指定 bot 的名称或 ID；没有这个 bot 时返回 502，`stderr` 里列出有哪些。`folder` 和 `effort` 列在 `ignored` 里。
- 一轮结束后可以用 `/send` 接着和同一个 bot 说，会话结束之后也可以。`/stop` 会让 bot 停下。bot 有问题要问时，结果是 `FAIL needs_input`，用 `/send` 回答。
- 一次只做一个任务。默认最长 600 秒，可以用 `plugins.json` 里的 `timeout` 改。
- Grok Bot 没开时，插件会带调试端口打开它，任务结束后不关。已经开着但没有调试端口时，`/start` 返回 502 并说明原因：请自己退出 Grok Bot 再派一次，插件不会替你关掉它。
- 环境变量（设在启动 paihuo 的环境里）：`GROKBOT_CDP_PORT`，默认 `9333`；`GROKBOT_APP`，默认 `/Applications/Grok Bot.app`。
- 只连本机的调试端口，不读登录信息。端口开着时，本机上的任何程序都能以登录的账号操作：用单独的账号，用完就退出 Grok Bot。

---

- `model` of `/start` selects the bot by name or id. If there is no such bot, the answer is 502, and `stderr` lists those that there are. `folder` and `effort` are listed in `ignored`.
- After a turn, `/send` goes on with the same bot, also after the session has ended. `/stop` tells the bot to stop. If the bot asks something, the result is `FAIL needs_input`: answer with `/send`.
- One task at a time. The limit is 600 seconds; `timeout` in `plugins.json` changes it.
- If Grok Bot is not open, the plugin opens it with the debug port and leaves it open. If it is open without that port, `/start` returns 502 and says so: quit Grok Bot yourself and try again; the plugin never quits it.
- Environment variables, set where paihuo is started: `GROKBOT_CDP_PORT`, by default `9333`; `GROKBOT_APP`, by default `/Applications/Grok Bot.app`.
- It connects only to the debug port of this computer and does not read login files. While the port is open, any program on this computer can act as the signed-in account: use a separate account, and quit Grok Bot when you are done.
