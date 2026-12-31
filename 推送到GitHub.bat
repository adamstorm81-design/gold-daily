@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
echo ==========================================
echo  把黄金预测云端任务推送到 GitHub 仓库
echo ==========================================
echo.

if not exist .git (
  echo [1/4] 初始化本地仓库 ...
  git init -b main >nul
  git config user.name "gold-daily-bot"
  git config user.email "gold-daily-bot@users.noreply.github.com"
) else (
  echo [1/4] 本地仓库已存在，跳过初始化
)

echo [2/4] 添加并提交文件 ...
git add -A
git commit -m "gold daily cloud runner" >nul 2>&1
if errorlevel 1 echo       （没有新改动，继续）

git remote get-url origin >nul 2>&1
if errorlevel 1 goto :ask

echo [3/4] 推送到 GitHub（首次会弹出浏览器登录，按提示授权）...
git push -u origin main
goto :done

:ask
echo.
set /p REPO_URL=请粘贴你的 GitHub 仓库地址（形如 https://github.com/你的用户名/gold-daily.git）: 
git remote add origin "!REPO_URL!"
echo [3/4] 推送到 GitHub（首次会弹出浏览器登录，按提示授权）...
git push -u origin main

:done
if errorlevel 1 (
  echo.
  echo [提示] 推送失败。常见原因：
  echo   1. 仓库地址写错（地址以 .git 结尾）
  echo   2. 仓库不是空仓库：新建仓库时不要勾选 README / .gitignore / license
  echo   3. 网络问题：重试一次，或在命令行手动执行 git push -u origin main
) else (
  echo.
  echo [4/4] 推送成功！接下来去 GitHub 仓库 Settings -^> Secrets and variables -^> Actions
  echo       添加 GOLD_SYNC_ENDPOINT 和 GOLD_SYNC_TOKEN 两个 Secret（见部署说明）。
)
echo.
pause
