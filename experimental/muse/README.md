# muse

`muse:gadget` 把任务交给你的 Muse，拿回回答，可以接着聊。它走 Meta 的 [Gadget SDK](https://github.com/facebookincubator/muse-gadget-sdk) 的方式：这台电脑和 Muse 配对一次，之后经 [muse-client](https://github.com/wong2/muse-client) 直接连接。不用登录 Cookie，也不操作网页。实验性：不是 Meta 的产品，随时可能失效；目前只和仿造的 Muse 试过，还没有用真的账号试过。

`muse:gadget` gives a task to your Muse and brings back the answer; the conversation can go on. It works the way of Meta's [Gadget SDK](https://github.com/facebookincubator/muse-gadget-sdk): this computer is paired with Muse once and then connects directly, with [muse-client](https://github.com/wong2/muse-client). It uses no login cookie and no web page. It is experimental: it is not from Meta and may stop working at any time. So far it has been tried only with a stand-in for Muse, not with a real account.

第一次用之前，要有：一台有蓝牙的 Mac，装了命令行工具（没有就运行 `xcode-select --install`）；装了 Muse App 的手机；[Node](https://nodejs.org) 22.19 或 24.5 以上。手机和 Mac 放近一点，都打开蓝牙，用你信任的网络。两边都要能直接连到 Meta：Mac 上的代理设置不起作用，手机要能连上 `hatch-api.meta.ai`。如果选完 Wi-Fi 之后配对停住了，就检查手机的网络。

1. 照 [experimental](../README.md) 装上这个文件夹，`NAME` 写 `muse`。然后装它用的两个包。以后每次更新插件，都要再装一次：

```bash
cd ~/.paihuo/plugins/muse
npm ci --ignore-scripts
```

`muse-client` 是第三方的非官方包，你的 token 和配对信息都会交给它。`package-lock.json` 保证每个人装到的内容一样，但不能证明它就是用公开的源码构建的。

2. 在 [gadgets.muse.ai/settings/sdk-tokens](https://gadgets.muse.ai/settings/sdk-tokens) 申请 SDK token，先读那里的条款。运行下面的命令，把 token 粘贴进去，屏幕上不会显示。macOS 问能不能用蓝牙时，选允许：

```bash
node setup.mjs pair
```

3. 在手机的 Muse App 里打开 Settings > Devices > Developer mode，允许 community devices，再点 Add Device。选终端里写的那个 `MuseGadgetXXXXXX`；提示是 community device 时继续；Wi-Fi 选 Use current connection。要在十分钟内做完。

4. 试一下能不能连上，不会发任务：

```bash
node setup.mjs check
```

5. 在 `plugins.json` 里加上 `{"name": "muse", "permission": "work"}`。要做很久的任务，再加 `"timeout": 1800`，默认是 600 秒。

要知道的：

- 任务的文字会发给 Meta 那里的你的 Muse。[SDK token 的条款](https://gadgets.muse.ai/sdk-terms)只允许个人的、非商业的用途，只能用你自己的账号。
- 一个会话是 Muse 里一个单独的 side chat。`/send` 在里面接着说，会话结束或 paihuo 重启之后也可以。Muse 在它自己的云端电脑上干活，所以 `folder`、`model` 和 `effort` 列在 `ignored` 里。插件不收发文件。
- 一次只做一个任务，正在做时再派会返回 429。如果你让 Muse 也能给 paihuo 派活，这也能拦住大多数绕圈；外面的任务不等结果就结束，或者中间经过另一台机器时，拦不住。
- Muse 要你批准时，这一轮马上结束，结果是 `FAIL needs_approval`。请在 Muse App 里决定，再用 `/send` 接着说。插件从不替你批准。Muse 给出选项或别的卡片时，结果是 `FAIL needs_input`，或者在回答里写明有一张卡片。
- `/stop` 和时间上限只是不再等：Muse 可能还在做，去 App 里看。任务发出去之后连接断了，插件不会再发一次。Muse 既没说在做、也没说做完时，10 秒没有动静就算这一轮结束，这时的回答可能只是中间的一句。
- Muse 睡着时，插件最多用两分钟叫醒它。叫不醒，或者 Muse 不让这台设备叫，就打开 Muse App 等几秒，再派一次。
- 配对信息和 SDK token 在 `~/Library/Application Support/MuseGadgetPair`，**没有加密**：拿到这些文件的人，能以你的名义给你的 Muse 发消息。配对没有成功时，token 也会留在那里。不要把它们贴到聊天、issue 或仓库里。
- 那是 `muse-client` 默认的文件夹，所以用它的别的程序共用这份配对。如果这台电脑已经这样配对过，就不用做第 2、3 步；解除配对或删掉这个文件夹，它们也就都连不上了。
- `paihuo scan` 说它可用（`ready`），不等于已经配对。用 `paihuo check-plugin ~/.paihuo/plugins/muse` 看还缺什么；它不联网，也不发任务。
- paihuo 服务的 `PATH` 里要有 `node`；没有就把完整路径写进 `plugin.json` 的 `cmd`。
- 没有别的配对在进行，却说 locked 时，删掉配对文件夹里的 `pair.lock`。`logs/<sid>.stderr.log` 里只有 Muse 发来的事件和状态的名字，没有内容。
- 不再用了：在 Muse App 的 Settings > Devices 里移除这个设备，在申请 token 的网页上删掉 token，运行 `node setup.mjs unpair`，删掉 `~/Library/Application Support/MuseGadgetPair` 和 `~/Library/Caches/muse-client`，从 `plugins.json` 里删掉它，最后删掉 `~/.paihuo/plugins/muse`。回答还在 paihuo 的 `logs/` 里，对话还在 Muse App 里。

---

Before the first task you need: a Mac with Bluetooth and the command line tools (if they are missing, run `xcode-select --install`); a phone with the Muse app; [Node](https://nodejs.org) 22.19, 24.5 or newer. Keep the phone and the Mac close together, with Bluetooth on, in a network that you trust. Both have to reach Meta directly: proxy settings of the Mac are not used, and the phone needs `hatch-api.meta.ai`. If pairing stops after you have chosen the Wi-Fi, check the phone's network.

1. Install this folder as [experimental](../README.md) says, with `muse` for `NAME`. Then install the two packages that it uses, again after each update of the plugin:

```bash
cd ~/.paihuo/plugins/muse
npm ci --ignore-scripts
```

`muse-client` is an unofficial package by somebody else, and it gets your token and the pairing. `package-lock.json` makes sure that everybody installs the same bytes, but does not prove that they were built from the published source.

2. Make an SDK token at [gadgets.muse.ai/settings/sdk-tokens](https://gadgets.muse.ai/settings/sdk-tokens), after reading the terms there. Run the command below and paste the token; it is not shown. If macOS asks about Bluetooth, allow it:

```bash
node setup.mjs pair
```

3. In the Muse app on the phone, open Settings > Devices > Developer mode, allow community devices, and choose Add Device. Select the `MuseGadgetXXXXXX` that the terminal names, go on when the app warns of a community device, and choose Use current connection for Wi-Fi. You have ten minutes.

4. See if it connects. This sends no task:

```bash
node setup.mjs check
```

5. Add `{"name": "muse", "permission": "work"}` to `plugins.json`. For long tasks add `"timeout": 1800`; the default is 600 seconds.

Good to know:

- The text of a task goes to your Muse at Meta. The [terms of the SDK token](https://gadgets.muse.ai/sdk-terms) allow only personal, non-commercial use, with your own account.
- A session is a side chat of its own in Muse. `/send` goes on in it, also after the session has ended or paihuo has restarted. Muse works on its own computer in the cloud, so `folder`, `model` and `effort` are listed in `ignored`. The plugin neither sends nor fetches files.
- One task at a time; another one gets 429 until it is over. If you let Muse give tasks to paihuo as well, this also stops most circles, but not one whose outer task ends without waiting, or that goes through another machine.
- If Muse wants your approval, the turn ends at once with `FAIL needs_approval`. Decide in the Muse app, then go on with `/send`. The plugin never approves anything for you. If Muse shows options or another card, the result is `FAIL needs_input`, or the answer says that there is a card.
- `/stop` and the time limit end only the waiting: Muse may go on, so look in the app. If the connection breaks after a task has gone out, the plugin does not send it again. If Muse says neither that it is working nor that it is done, 10 seconds of silence end the turn, and the answer may then be an interim one.
- If Muse is asleep, the plugin tries for up to two minutes to wake it. If that fails, or Muse does not let this device do it, open the Muse app, wait a few seconds and send the task again.
- The pairing and the SDK token are in `~/Library/Application Support/MuseGadgetPair` and are **not encrypted**: whoever has these files can write to your Muse in your name. The token stays there also if pairing fails. Never put them into a chat, an issue or a repository.
- That is the default folder of `muse-client`, so other programs that use it share the pairing. If this computer has been paired that way already, leave out steps 2 and 3; if you unpair it or delete the folder, all of them lose their access.
- That `paihuo scan` calls it `ready` (可用) does not mean that it is paired. `paihuo check-plugin ~/.paihuo/plugins/muse` says what is missing; it uses no network and sends no task.
- The `PATH` of the paihuo service needs `node`; if it has none, write the full path into `cmd` of `plugin.json`.
- If it says locked although nothing else is pairing, delete `pair.lock` in the folder of the pairing. `logs/<sid>.stderr.log` has only the names of the events and states that Muse sends, not what they say.
- To undo it: remove the device in the Muse app (Settings > Devices), delete the token on the page where you made it, run `node setup.mjs unpair`, delete `~/Library/Application Support/MuseGadgetPair` and `~/Library/Caches/muse-client`, take the entry out of `plugins.json`, and delete `~/.paihuo/plugins/muse` last. The answers stay in `logs/` of paihuo, and the chats in the Muse app.
