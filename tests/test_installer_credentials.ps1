# Offline regression: run the shipped credential-selection functions against an
# in-memory user/machine environment. Never invoke the installer main functions
# or touch registry, PATH, installed files, real credentials, or model endpoints.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$root = Split-Path -Parent $PSScriptRoot
$script:checks = 0

function Assert-True([bool]$condition, [string]$message) {
  if (-not $condition) { throw $message }
  $script:checks++
}

function Parse-Script([string]$path) {
  $tokens = $null
  $errors = $null
  $ast = [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
  Assert-True ($errors.Count -eq 0) "Invalid PowerShell in $path"
  return $ast
}

function Function-Source($ast, [string]$name) {
  $functions = @($ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
  }, $true))
  if ($functions.Count -ne 1) { throw "Expected one function named $name" }
  return $functions[0].Extent.Text
}

$installAst = Parse-Script (Join-Path $root 'installer/install.ps1')
$uninstallAst = Parse-Script (Join-Path $root 'installer/uninstall.ps1')
Assert-True ($installAst.Extent.Text -notmatch 'OPENAI_API_KEY') 'Installer must not use the generic key'
Assert-True ($uninstallAst.Extent.Text -notmatch 'OPENAI_API_KEY') 'Uninstaller must not use the generic key'

# Verify the full script calls the tested functions. Optional cleanup stays opt-in.
Assert-True ((Function-Source $installAst 'main') -match 'Configure-ApiKeys \$ApiKey \$GeminiApiKey \$OpenRouterApiKey') 'Installer main must use credential setup'
Assert-True ((Function-Source $uninstallAst 'main') -match 'if \(\$RemoveEnvVars\) \{ Clear-ConfiguredEnvVars \}') 'Cleanup must remain opt-in'

# Replace only the environment/I/O boundaries in the isolated test process.
function Set-UserEnvVar([string]$name, [string]$value) {
  $script:user[$name] = $value
}
function Test-ProviderEnvVar([string]$name) {
  $script:reads += $name
  return ($script:user.ContainsKey($name) -or $script:machine.ContainsKey($name))
}
function Remove-UserEnvVar([string]$name) {
  $script:removals += $name
  if (-not $script:user.ContainsKey($name)) { return $false }
  $script:user.Remove($name)
  return $true
}
function Write-Step([string]$msg) {}
function Write-Ok([string]$msg) { $script:ok += $msg }
function Write-Warn2([string]$msg) { $script:warnings += $msg }
function Write-Note([string]$msg) { $script:notes += $msg }

. ([scriptblock]::Create((Function-Source $installAst 'Configure-ApiKeys')))
. ([scriptblock]::Create((Function-Source $uninstallAst 'Clear-ConfiguredEnvVars')))

function Reset-FakeEnv {
  $script:user = @{ OPENAI_API_KEY = 'synthetic-openai' }
  $script:machine = @{}
  $script:reads = @()
  $script:removals = @()
  $script:ok = @()
  $script:warnings = @()
  $script:notes = @()
}

Reset-FakeEnv
Configure-ApiKeys '' '' ''
Assert-True ($script:warnings.Count -eq 1) 'OpenAI alone must not look like a configured provider'
Assert-True ($script:reads -notcontains 'OPENAI_API_KEY') 'Installer must not read OpenAI key'
Assert-True (($script:notes -join ' ') -match 'DASHSCOPE_API_KEY') 'Migration hint must use provider-specific variable'
Assert-True ($script:user.OPENAI_API_KEY -eq 'synthetic-openai') 'Discovery must preserve OpenAI key'
Assert-True (-not $script:user.ContainsKey('DASHSCOPE_API_KEY')) 'Discovery must not copy the old key'

Reset-FakeEnv
Configure-ApiKeys 'synthetic-qwen' 'synthetic-gemini' 'synthetic-router'
Assert-True ($script:user.DASHSCOPE_API_KEY -eq 'synthetic-qwen') 'ApiKey must be written only as DashScope'
Assert-True ($script:user.OPENAI_API_KEY -eq 'synthetic-openai') 'Setup must preserve the unrelated OpenAI key'
Assert-True ($script:user.GEMINI_API_KEY -eq 'synthetic-gemini') 'Gemini parameter must still work'
Assert-True ($script:user.OPENROUTER_API_KEY -eq 'synthetic-router') 'OpenRouter parameter must still work'
Assert-True (($script:ok -join ' ') -notmatch 'synthetic-') 'Setup should not print key values'

Reset-FakeEnv
$script:machine.ALIBABA_TOKEN_PLAN_API_KEY = 'synthetic-token-plan'
Configure-ApiKeys '' '' ''
Assert-True ($script:warnings.Count -eq 0) 'Existing token-plan key must be detected'
Assert-True (($script:ok -join ' ') -match 'ALIBABA_TOKEN_PLAN_API_KEY') 'Detection should name the configured key'

Reset-FakeEnv
$script:user.DASHSCOPE_API_KEY = 'synthetic-qwen'
$script:user.LEGIBLE_CODER_BASE_URL = 'http://localhost:1234/v1'
$script:user.UNRELATED_SETTING = 'preserve'
$script:machine.GEMINI_API_KEY = 'synthetic-machine'
Clear-ConfiguredEnvVars
Assert-True ($script:user.OPENAI_API_KEY -eq 'synthetic-openai') 'Opt-in cleanup must preserve OpenAI key'
Assert-True ($script:removals -notcontains 'OPENAI_API_KEY') 'Cleanup must never target OpenAI key'
Assert-True (-not $script:user.ContainsKey('DASHSCOPE_API_KEY')) 'Opt-in cleanup must still remove Qwen setting'
Assert-True (-not $script:user.ContainsKey('LEGIBLE_CODER_BASE_URL')) 'Opt-in cleanup must still remove CLI settings'
Assert-True ($script:user.UNRELATED_SETTING -eq 'preserve') 'Cleanup must preserve unrelated settings'
Assert-True ($script:machine.GEMINI_API_KEY -eq 'synthetic-machine') 'Cleanup must not change machine scope'
Clear-ConfiguredEnvVars
Assert-True ($script:user.OPENAI_API_KEY -eq 'synthetic-openai') 'Repeated cleanup must preserve OpenAI key'

Write-Output "Passed $script:checks offline installer credential checks."
