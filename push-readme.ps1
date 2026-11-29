$env:GIT_TERMINAL_PROMPT = "0"
$env:GIT_CONFIG_COUNT = "1"
$env:GIT_CONFIG_KEY_0 = "credential.helper"
$env:GIT_CONFIG_VALUE_0 = "!'C:/Program Files/GitHub CLI/gh.exe' auth git-credential"
git push origin master
exit $LASTEXITCODE
