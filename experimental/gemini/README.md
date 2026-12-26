# gemini

`gemini:web` 在 Chrome 里打开 [gemini.google.com](https://gemini.google.com/app)，把任务发给 Gemini，拿回回答和图片，可以接着聊。实验性，不保证长期维护：它依赖网页的界面，不是官方接口，网页一改就可能失效。安装见 [experimental](../README.md)。

`gemini:web` opens [gemini.google.com](https://gemini.google.com/app) in Chrome, gives the task to Gemini and brings back the answer with its pictures; the conversation can go on. It is experimental, and long-term maintenance is not promised: it depends on that page, not on an official interface, and a change there may break it. To install it, see [experimental](../README.md).

**这样用，Google 账号有被限制或关掉的可能，而且是整个账号，不只是 Gemini。** Google 的条款禁止违反 robots.txt 等规则的自动访问，Gemini 的 robots.txt 不允许 `/app/`；你自己运行的程序算不算在内，并不清楚。请用单独的 Google 账号。出处见 [experimental](../README.md)。这不是法律意见。

**Google may restrict or close your account for such use: the whole Google account, not only Gemini.** Its terms forbid automated access that breaks rules such as robots.txt, and the robots.txt of Gemini disallows `/app/`; whether that covers a program that you run for yourself is not clear. Use a separate Google account. For the sources, see [experimental](../README.md). This is not legal advice.

第一次用之前，打开一个单独的 Chrome，在里面登录一次。以前内置时登录过的不用再登录。

Before the first task, open a Chrome of its own and sign in there once. If you did that when it was built in, you are still signed in.

```bash
python3 ~/.paihuo/plugins/gemini/gemini_web.py launch
```

- 登录信息在单独的 profile 里，默认是 paihuo 目录下的 `chrome-profile/`（权限 `0700`），更新插件不会动它，也不碰你日常的 Chrome。插件不读取登录信息，不导出 Cookie，只操作页面。
- 以后没有可用的 Chrome 开着时，派任务会自己在后台打开这个 Chrome。从没用过 `launch` 时不会打开，任务会失败并说明怎么做。没登录时也一样。
- 任务打开的 Chrome，在一个会话空闲 15 分钟、自己结束时会关掉，前提是里面只剩空白页和 Gemini 首页，首页里没有写过字，也没有问过话。你用 `launch` 打开的不会自己关。会话用 `/stop` 或 `/archive` 结束，或给别的会话让位时，Chrome 先留着：要关就退出它，或运行 `gemini_web.py cleanup --close-browser`。
- 也可以用日常的 Chrome，但那样用的是其中登录的账号，上面说的风险就由它承担：在 `chrome://inspect/#remote-debugging` 里允许远程调试。配置的端口没有回应时，插件会去找它。`launch` 只看自己的端口；端口被别的程序占用时会报错，请把 `GEMINI_CDP_PORT` 设成别的端口，paihuo 也要用同一个值。
- 标签页在后台打开，不抢键盘。想看着它做，把 `GEMINI_BRING_TO_FRONT` 设成 `1`；这样的标签页要自己关。
- `/send` 在原来的标签页里接着聊。插件空闲后结束了，或者 paihuo 重启过，也能接着聊。标签页已关，或已转到别的网页或对话时，会在新标签页里重新打开原来的对话，不会用别的 Gemini 标签页。
- `model` 选模型，`effort` 选思考程度，`/start` 和 `/send` 都可以给，一直用到下次换。可选的值在 `/targets` 这一行的 `models` 和 `efforts` 里；当前账号用不了时，这一轮会失败，并说明原因。换到没有思考程度的模型时，以前给的 `effort` 先不用；和它一起给 `effort`，这一轮会失败。不给就不动页面上的选择。`folder` 列在 `ignored` 里。
- 页面出错、没有回答时（例如 “Something went wrong”），会再发一次；还是出错，这一轮就失败。Gemini 不肯做，就是它的回答，不会再发。要画图的任务（按文字里的词判断）会去掉 `"report": true` 加的那句话，免得它被画进图里；这时 `result` 就是图片的路径。
- 一次只做一个任务，正在做时再派会返回 429。可以同时有好几段对话，轮流 `/send`。默认最长 600 秒，可以用 `plugins.json` 里的 `timeout` 改。
- 到了时间上限，或任务发出去之后出错，插件会让 Gemini 停下。页面短暂断开时，它会重新连接。没能发出去的任务很快就会失败，并说明原因。
- 一轮进行中，如果你在它的标签页里打开别的网页或对话，这一轮会失败；那里的内容不会当作结果，插件也不会在那里点停止。
- 会话的进程结束时（`/stop`、`/archive`、空闲 15 分钟、给别的会话让位，或 paihuo 停止），它打开的标签页会关掉；对话还在 Gemini 里。这些时候不关：你正看着它，输入框里有字，里面换了别的网页或对话，正在写回答，或它是最后一个标签页。日常的 Chrome 里的标签页都不关，请自己关。
- 回答里的图片存在 `logs/files/<sid>/` 里，路径写在回答和 `result` 里，也在 `/show` 的 `files` 里。一次回答最多 20 张，每张最大 50 MB，一共最多下载 120 秒；文件头不是图片的不存。其余的在回答里仍是网址。拿到的图片太小时，会点页面上的下载按钮要原图；在日常的 Chrome 里不点，因为那时你自己的下载也会到插件的临时目录里。它们随会话的日志一起清理，要留的请复制出来。
- 用同样的写法，`check` 查看状态，`run [--model MODEL] [--effort EFFORT] <prompt>` 不经过 paihuo 直接问一次，`cleanup` 关掉插件被强行结束时留下的标签页，加上 `--close-browser` 就把单独的 Chrome 也关掉；还有会话开着时（空闲的也算），它什么都不关，先用 `/stop` 结束那个会话。`gemini_web_images.py` 单独下载图片：`tabs` 列出标签页，`fetch [--target-id ID|--tab-url URL] [--out-dir DIR] [--all] [--full-size]` 下载一个对话里的，`run [--out-dir DIR] <prompt>` 问一次并下载。这两个文件单独用时，图片默认存在 `logs/images/` 里，可以用 `GEMINI_IMAGES_DIR` 改。
- 环境变量（设在启动 paihuo 的环境里）：`GEMINI_CDP_PORT`，默认 `9222`；`GEMINI_CDP_WS_URL`；`GEMINI_CHROME_BIN`，Linux 上要设，因为默认的是 macOS 的位置；`GEMINI_CHROME_PROFILE`；`GEMINI_WEB_URL`；`GEMINI_BRING_TO_FRONT`；`GEMINI_IDLE_CLOSE_BROWSER_SEC`，最后一轮过去多少秒之后，会话结束时才关 Chrome，默认 `870`；会话空闲 900 秒就结束，所以设成 `0` 或比 900 大得多的数，就从不自己关。
- 调试端口开着时，本机上的任何程序都能以其中登录的账号操作：用单独的账号，用完关掉那个 Chrome。

---

- The sign-in is in a profile of its own, by default `chrome-profile/` in the folder of paihuo (mode `0700`); an update of the plugin does not touch it, and your everyday Chrome is left alone. The plugin does not read the sign-in or export cookies; it works only with the page.
- From then on, a task opens this Chrome itself, in the background, if none that the plugin can use is open. If `launch` was never used, it does not: the task fails and says what to do. The same goes if you are not signed in.
- A Chrome that a task has opened is closed when a session ends by itself after 15 idle minutes, if only blank pages and start pages of Gemini are left in it, with nothing written or asked there. One that you have opened with `launch` is never closed by itself. When a session ends by `/stop` or `/archive`, or makes room for another, Chrome stays for now: quit it, or run `gemini_web.py cleanup --close-browser`.
- It also works with your everyday Chrome, but then with the account that is signed in there, which takes the risk described above: allow remote debugging at `chrome://inspect/#remote-debugging`. The plugin looks for it if nothing answers on its own port. `launch` looks only at that port; if another program uses it, `launch` fails and says so. Then set `GEMINI_CDP_PORT` to another port, for paihuo too.
- The tab is opened in the background and does not take the keyboard. To watch it, set `GEMINI_BRING_TO_FRONT` to `1`; then close the tabs yourself.
- `/send` goes on in the same conversation, also after the idle plugin has ended or paihuo has restarted. If its tab is closed, or shows another site or conversation by now, the conversation is opened again in a new tab; another Gemini tab is never used.
- `model` chooses the model and `effort` the thinking level, in `/start` and in `/send`; they count until you choose others. The values are in `models` and `efforts` of its row in `/targets`. If your account cannot use one, the turn fails and says why. With a model that has no thinking level, an earlier `effort` is left out; if you give both together, the turn fails. Without them, the choice on the page stays as it is. `folder` is listed in `ignored`.
- If the page shows an error in the place of an answer, such as "Something went wrong", the task is sent once more; if that fails too, so does the turn. If Gemini does not want to do a task, that is its answer, and it is not sent again. A task for a picture, judged by the words in it, is sent without the sentence that `"report": true` adds, which might end up in the picture; `result` then has the paths of the pictures.
- One task at a time; another one gets 429 until it is over. There can be several conversations, with `/send` to one after the other. The limit is 600 seconds; `timeout` in `plugins.json` changes it.
- At the time limit, or after an error once the task was sent, the plugin asks Gemini to stop. If the page is gone for a moment, the plugin connects again. A task that could not be sent fails soon, with the reason.
- If you open another site or conversation in its tab during a turn, the turn fails; what is there is not taken as the result, and the plugin does not press stop there.
- When the process of a session ends (`/stop`, `/archive`, 15 idle minutes, to make room for another session, or the end of paihuo), the tab that it has opened is closed; the conversation stays in Gemini. It is not closed if you are looking at it, if there is text in the editor, if it shows another site or conversation, while an answer is being written, or if it is the last tab. In your everyday Chrome no tab is closed: close them yourself.
- The pictures of an answer are saved in `logs/files/<sid>/`. Their paths are in the answer, in `result` and in `files` of `/show`. At most 20 for an answer, 50 MB each and 120 seconds for all, and only what has the file header of a picture; the others stay web addresses in the answer. If a picture comes in a small size, the plugin presses the download button of the page to get the full one; not in your everyday Chrome, because a download of your own would go to the temporary folder of the plugin, too. They are cleaned up with the logs of the session, so copy what you want to keep.
- In the same way, `check` shows the state, `run [--model MODEL] [--effort EFFORT] <prompt>` asks once without paihuo, and `cleanup` closes tabs that a killed plugin has left behind; with `--close-browser`, it closes the separate Chrome, too. While a session is open, also an idle one, it closes nothing: end that with `/stop` first. `gemini_web_images.py` downloads pictures on its own: `tabs` lists the tabs, `fetch [--target-id ID|--tab-url URL] [--out-dir DIR] [--all] [--full-size]` gets those of a conversation, and `run [--out-dir DIR] <prompt>` asks once and gets them. When you run the two files yourself, pictures go to `logs/images/`, or to where `GEMINI_IMAGES_DIR` says.
- Environment variables, set where paihuo is started: `GEMINI_CDP_PORT`, by default `9222`; `GEMINI_CDP_WS_URL`; `GEMINI_CHROME_BIN`, needed on Linux, because the default is the place on macOS; `GEMINI_CHROME_PROFILE`; `GEMINI_WEB_URL`; `GEMINI_BRING_TO_FRONT`; `GEMINI_IDLE_CLOSE_BROWSER_SEC`: how many seconds after the last turn the end of a session closes Chrome, by default `870`. A session ends after 900 idle seconds, so with `0`, or with much more than 900, Chrome is never closed by itself.
- While the debug port is open, any program on this computer can act as the accounts signed in there: use a separate account, and close that Chrome when you are done.
