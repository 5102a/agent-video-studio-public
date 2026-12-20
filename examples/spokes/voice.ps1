#requires -Version 5.1
param([Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$directory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
if ($directory.StartsWith('\\') -or (Test-Path -LiteralPath $directory)) {
    throw 'Choose a new local output directory.'
}

Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $installed = @($synth.GetInstalledVoices() | Where-Object { $_.Enabled })
    if ($installed.Count -eq 0) { throw 'No enabled local speech voice is installed.' }
    $lines = @(
        'A wheel turns forward, yet it seems to rotate backward.',
        'Twelve identical spokes repeat every thirty degrees.',
        'A twenty-seven degree step looks like a three degree reverse step.',
        'This is temporal aliasing: the image skips the motion between samples.'
    )
    $synth.SelectVoice($installed[0].VoiceInfo.Name)
    $folder = New-Item -ItemType Directory -Path $directory
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $path = Join-Path $folder.FullName ('{0:D2}.wav' -f ($i + 1))
        $synth.SetOutputToWaveFile($path)
        try {
            $synth.Speak($lines[$i])
        } finally {
            $synth.SetOutputToNull()
        }
        $info = Get-Item -LiteralPath $path
        if ($info.Length -le 44) { throw "Incomplete speech file $path." }
        $header = [IO.File]::ReadAllBytes($path)
        if ([Text.Encoding]::ASCII.GetString($header, 0, 4) -ne 'RIFF' -or
            [Text.Encoding]::ASCII.GetString($header, 8, 4) -ne 'WAVE') {
            throw "Invalid WAVE header in $path."
        }
    }
} finally {
    $synth.Dispose()
}
