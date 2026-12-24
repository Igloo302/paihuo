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
- 一问一答：每次 `/start` 都新建一个任务，`/send` 返回 400。`folder`、`model` 和 `effort` 列在 `ignored` 里。一次只做一个任务，默认最长 600 秒，可以用 `plugins.json` 里的 `timeout` 改。
- 任务在云端电脑里运行：切换不过去就不发送；回答时如果出现动手执行的动作，或切回了本机，插件会立即停下并判为失败，不采用那个回答。
- 豆包工作已经开着但没有调试端口时，任务会失败并说明原因：请自己退出它再派一次，插件不会替你关掉它。
- 环境变量（设在启动 paihuo 的环境里）：`DOUBAO_CDP_PORT`，默认 `9334`；`DOUBAO_APP`；`DOUBAO_PROFILE`。
- 调试端口开着时，本机上的任何程序都能以登录的账号操作：用单独的账号，用完就运行 `close` 或退出豆包工作。

---

- In the same way, `check` shows the state, `close` closes the instance with the debug port, and `run <prompt>` asks once without paihuo.
- The sign-in is in a profile of its own, by default `doubao-profile/` in the folder of paihuo (mode `0700`); an update of the plugin does not touch it. The plugin neither reads nor decrypts the sign-in; it works only with the page and does not move the mouse.
- One question, one answer: every `/start` makes a new task, and `/send` returns 400. `folder`, `model` and `effort` are listed in `ignored`. One task at a time. The limit is 600 seconds; `timeout` in `plugins.json` changes it.
- A task runs on the cloud computer. If the plugin cannot switch to it, nothing is sent. If the answer begins to carry out actions, or switches back to this computer, the plugin stops it at once, and the turn fails without that answer.
- If Doubao Work is open without the debug port, the task fails and says so: quit it yourself and try again; the plugin never quits it.
- Environment variables, set where paihuo is started: `DOUBAO_CDP_PORT`, by default `9334`; `DOUBAO_APP`; `DOUBAO_PROFILE`.
- While the debug port is open, any program on this computer can act as the signed-in account: use a separate account, and run `close` or quit Doubao Work when you are done.
