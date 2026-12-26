# doubao

`doubao:desktop` 在豆包工作里新建一个任务，拿回回答。实验性，不保证长期维护：它依赖豆包工作（`DoubaoWork.app`）或豆包（`Doubao.app`）的界面，不是官方接口，界面一改就可能失效。安装见 [experimental](../README.md)。

`doubao:desktop` makes a new task in Doubao Work and brings back the answer. It is experimental and not maintained: it depends on the window of Doubao Work (`DoubaoWork.app`) or Doubao (`Doubao.app`), not on an official interface, and a change there may break it. To install it, see [experimental](../README.md).

第一次用之前，打开并登录一次。以前内置时登录过的不用再登录。

Before the first task, open it and sign in once. If you did that when it was built in, you are still signed in.

```bash
python3 ~/.paihuo/plugins/doubao/doubao_desktop.py launch
```

- 用同样的写法，`check` 查看状态，`close` 关闭带调试端口的实例，`run <prompt>` 不经过 paihuo 直接问一次。
- 登录信息在单独的 profile 里，默认是 paihuo 目录下的 `doubao-profile/`（权限 `0700`），更新插件不会动它。插件不读取也不解密登录信息，只操作页面，不移动鼠标。
- 一问一答：每次 `/start` 都新建一个任务，`/send` 返回 400。`folder`、`model` 和 `effort` 列在 `ignored` 里。一次只做一个任务，默认最长 600 秒；用工具的任务可能要更久，用 `plugins.json` 里的 `timeout` 改。
- 任务在云端电脑里运行：切换不过去就不发送。它在那里可以用工具，例如运行代码、操作文件；工具用得久不算卡住，但时间上限照样算。拿回来的是最后一个工具之后的文字。用完工具却没有再写文字，或者豆包工作自己说没有成功时，这一轮算失败；它写过的文字还在它的窗口里。
- 它要是换到你的电脑上，或者用了工具却看不出在哪里运行，插件就停下任务，判为失败，不采用那个回答。插件大约每秒看一次；页面没有写明在哪里运行时，要等 5 秒左右才停，但用到读写本地文件的工具时不等。所以在停下之前它可能已经动过手。停不下来时，结果里会说，请到它的窗口里看。要允许它用你的电脑，在 `plugins.json` 里给 `doubao` 写 `"permission": "work"`；任务仍然从云端开始。
- 豆包工作要你确认某一步时，请在它的窗口里点；插件不会替你点。
- 豆包工作已经开着但没有调试端口时，任务会失败并说明原因：请自己退出它再派一次，插件不会替你关掉它。
- 环境变量（设在启动 paihuo 的环境里）：`DOUBAO_CDP_PORT`，默认 `9334`；`DOUBAO_APP`；`DOUBAO_PROFILE`。
- 调试端口开着时，本机上的任何程序都能以登录的账号操作：用单独的账号，用完就运行 `close` 或退出豆包工作。

---

- In the same way, `check` shows the state, `close` closes the instance with the debug port, and `run <prompt>` asks once without paihuo.
- The sign-in is in a profile of its own, by default `doubao-profile/` in the folder of paihuo (mode `0700`); an update of the plugin does not touch it. The plugin neither reads nor decrypts the sign-in; it works only with the page and does not move the mouse.
- One question, one answer: every `/start` makes a new task, and `/send` returns 400. `folder`, `model` and `effort` are listed in `ignored`. One task at a time. The limit is 600 seconds, which can be too short for a task with tools; `timeout` in `plugins.json` changes it.
- A task runs on the cloud computer. If the plugin cannot switch to it, nothing is sent. The app may use its tools there, such as running code or working on files. A tool that takes long is not taken for a fault, but the time limit still counts. The answer is the text after the last tool. If none comes after it, or Doubao Work itself says that it did not succeed, the turn fails; what it has written is still in its window.
- If the app switches to your computer, or uses a tool and does not show where, the plugin stops the task, and the turn fails without that answer. The plugin looks about once a second. If the page does not say where the task runs, it waits about 5 seconds before it stops the task, but not if a tool reads or writes local files. So the app may have done something on your computer before that. If the task cannot be stopped, the result says so: then look at its window. To let it use your computer, write `"permission": "work"` for `doubao` in `plugins.json`; a task still begins in the cloud.
- If Doubao Work asks you to confirm a step, do that in its window; the plugin does not do it for you.
- If Doubao Work is open without the debug port, the task fails and says so: quit it yourself and try again; the plugin never quits it.
- Environment variables, set where paihuo is started: `DOUBAO_CDP_PORT`, by default `9334`; `DOUBAO_APP`; `DOUBAO_PROFILE`.
- While the debug port is open, any program on this computer can act as the signed-in account: use a separate account, and run `close` or quit Doubao Work when you are done.
