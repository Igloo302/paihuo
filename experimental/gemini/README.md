# gemini

`gemini:web` 在 Chrome 里打开 [gemini.google.com](https://gemini.google.com/app)，把任务发给 Gemini，拿回回答和图片，可以接着聊。实验性，不保证长期维护：它依赖网页的界面，不是官方接口，网页一改就可能失效。安装见 [experimental](../README.md)。

`gemini:web` opens [gemini.google.com](https://gemini.google.com/app) in Chrome, gives the task to Gemini and brings back the answer with its pictures; the conversation can go on. It is experimental and not maintained: it depends on that page, not on an official interface, and a change there may break it. To install it, see [experimental](../README.md).

第一次用之前，打开一个单独的 Chrome，在里面登录一次。以前内置时登录过的不用再登录。

Before the first task, open a Chrome of its own and sign in there once. If you did that when it was built in, you are still signed in.

```bash
python3 ~/.paihuo/plugins/gemini/gemini_web.py launch
```

- 登录信息在单独的 profile 里，默认是 paihuo 目录下的 `chrome-profile/`（权限 `0700`），更新插件不会动它，也不碰你日常的 Chrome。插件不读取登录信息，不导出 Cookie，只操作页面。
- 以后没有可用的 Chrome 开着时，派任务会自己打开这个 Chrome。从没用过 `launch` 时不会打开，任务会失败并说明怎么做。没登录时也一样。
- 也可以用日常的 Chrome 和其中登录的账号：在 `chrome://inspect/#remote-debugging` 里允许远程调试。配置的端口没有回应时，插件会去找它。`launch` 只看自己的端口；端口被别的程序占用时会报错，请把 `GEMINI_CDP_PORT` 设成别的端口，paihuo 也要用同一个值。
- `/send` 在原来的标签页里接着聊。插件空闲后结束了，或者 paihuo 重启过，也能接着聊。标签页已关，或已转到别的网页或对话时，会在新标签页里重新打开原来的对话，不会用别的 Gemini 标签页。`folder`、`model` 和 `effort` 列在 `ignored` 里。
- 一次只做一个任务，正在做时再派会返回 429。可以同时有好几段对话，轮流 `/send`。默认最长 600 秒，可以用 `plugins.json` 里的 `timeout` 改。
- 一轮进行中，如果你在它的标签页里打开别的网页或对话，这一轮会失败；那里的内容不会当作结果，插件也不会在那里点停止。`/archive` 之后标签页仍开着，请自己关。
- 回答里的图片存在 `logs/files/<sid>/` 里，路径写在回答和 `result` 里，也在 `/show` 的 `files` 里。一次回答最多 20 张，每张最大 50 MB，一共最多下载 120 秒；其余的在回答里仍是网址。它们随会话的日志一起清理，要留的请复制出来。
- 用同样的写法，`check` 查看状态，`run <prompt>` 不经过 paihuo 直接问一次。`gemini_web_images.py` 单独下载图片：`tabs` 列出标签页，`fetch [--target-id ID|--tab-url URL] [--out-dir DIR] [--all] [--full-size]` 下载一个对话里的，`run [--out-dir DIR] <prompt>` 问一次并下载。这两个文件单独用时，图片默认存在 `logs/images/` 里，可以用 `GEMINI_IMAGES_DIR` 改。
- 环境变量（设在启动 paihuo 的环境里）：`GEMINI_CDP_PORT`，默认 `9222`；`GEMINI_CDP_WS_URL`；`GEMINI_CHROME_BIN`，Linux 上要设，因为默认的是 macOS 的位置；`GEMINI_CHROME_PROFILE`；`GEMINI_WEB_URL`。
- 调试端口开着时，本机上的任何程序都能以其中登录的账号操作：用单独的账号，用完关掉那个 Chrome。

---

- The sign-in is in a profile of its own, by default `chrome-profile/` in the folder of paihuo (mode `0700`); an update of the plugin does not touch it, and your everyday Chrome is left alone. The plugin does not read the sign-in or export cookies; it works only with the page.
- From then on, a task opens this Chrome itself if none that the plugin can use is open. If `launch` was never used, it does not: the task fails and says what to do. The same goes if you are not signed in.
- It also works with your everyday Chrome and the account there: allow remote debugging at `chrome://inspect/#remote-debugging`. The plugin looks for it if nothing answers on its own port. `launch` looks only at that port; if another program uses it, `launch` fails and says so. Then set `GEMINI_CDP_PORT` to another port, for paihuo too.
- `/send` goes on in the same tab, also after the idle plugin has ended or paihuo has restarted. If the tab is closed, or shows another site or conversation by now, the conversation is opened again in a new tab; another Gemini tab is never used. `folder`, `model` and `effort` are listed in `ignored`.
- One task at a time; another one gets 429 until it is over. There can be several conversations, with `/send` to one after the other. The limit is 600 seconds; `timeout` in `plugins.json` changes it.
- If you open another site or conversation in its tab during a turn, the turn fails; what is there is not taken as the result, and the plugin does not press stop there. After `/archive` the tab stays open, so close it yourself.
- The pictures of an answer are saved in `logs/files/<sid>/`. Their paths are in the answer, in `result` and in `files` of `/show`. At most 20 for an answer, 50 MB each and 120 seconds for all; the others stay web addresses in the answer. They are cleaned up with the logs of the session, so copy what you want to keep.
- In the same way, `check` shows the state, and `run <prompt>` asks once without paihuo. `gemini_web_images.py` downloads pictures on its own: `tabs` lists the tabs, `fetch [--target-id ID|--tab-url URL] [--out-dir DIR] [--all] [--full-size]` gets those of a conversation, and `run [--out-dir DIR] <prompt>` asks once and gets them. When you run the two files yourself, pictures go to `logs/images/`, or to where `GEMINI_IMAGES_DIR` says.
- Environment variables, set where paihuo is started: `GEMINI_CDP_PORT`, by default `9222`; `GEMINI_CDP_WS_URL`; `GEMINI_CHROME_BIN`, needed on Linux, because the default is the place on macOS; `GEMINI_CHROME_PROFILE`; `GEMINI_WEB_URL`.
- While the debug port is open, any program on this computer can act as the accounts signed in there: use a separate account, and close that Chrome when you are done.
