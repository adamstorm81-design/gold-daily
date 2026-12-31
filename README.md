# gold-daily

黄金预测系统（v0.9.47）云端每日任务：GitHub Actions 每天北京时间 08:30 在云端跑一遍预测引擎，
把首页需要的精简快照（约 9KB）发布到微信云开发，供微信小程序读取。

## 一次性配置
1. 仓库 **Settings → Secrets and variables → Actions → New repository secret**，添加两个 Secret：
   - `GOLD_SYNC_ENDPOINT`：云函数 `goldSync` 的 HTTP 访问地址（`https://<环境ID>.service.tcloudbase.com/<路径>`）
   - `GOLD_SYNC_TOKEN`：发布口令（与小程序云函数 `goldSync/index.js` 里的 `TOKEN` 一致）
2. 打开 **Actions** 标签页 → 左侧 `gold-daily-publish` → 右侧 **Run workflow** 手动跑一次，约 1~2 分钟。
   日志里看到 `[run_cloud] 发布成功 updated_at=... bytes=...` 即成功。

## 定时
- `.github/workflows/gold-daily.yml` 里 `cron: '30 0 * * *'` 是 **UTC 00:30 = 北京时间 08:30**，每天一次。
- 想改时间改这一行即可（UTC = 北京时间 - 8 小时）。
- GitHub 的定时任务在高峰期可能延迟几分钟到几十分钟；Public 仓库连续 60 天无提交时 GitHub 会自动停用 schedule，
  到 Actions 页面点一下 **Enable workflow**（或手动 Run workflow）即可恢复。

## 手动本地调试
```bash
pip install requests numpy
python run_cloud.py --dry-run
```

## 说明
- 引擎每次运行以仓库里的 `history/` 为起点，账本改动不会回写仓库（云端无状态，小程序只读最新快照）。
- 每日任务会先抓新浪日 K 做增量更新（失败自动回退仓库内快照），再全量抓取行情/宏观因子并构建预测。
- 不提交 `cloud_sync_config.json`（已加入 .gitignore），口令只放 GitHub Secrets。
