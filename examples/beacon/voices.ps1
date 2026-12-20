#requires -Version 5.1
param(
    [Parameter(Mandatory)]
    [ValidateNotNullOrEmpty()]
    [string]$OutputDirectory
)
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
    $lineSet = @(
        'The harbour lights grow dim.',
        'A small glow appears.',
        'One careful step at a time.',
        'Lift it toward the sky.',
        'Hold the light steady.',
        'The shore answers with light.'
    )
    $folder = New-Item -ItemType Directory -Path $directory
    for ($i = 0; $i -lt $lineSet.Count; $i++) {
        $candidate = if ($installed.Count -ge 2) { $installed[$i % 2] } else { $installed[0] }
        $synth.SelectVoice($candidate.VoiceInfo.Name)
        $path = Join-Path $folder.FullName ('{0:D2}.wav' -f ($i + 1))
        $synth.SetOutputToWaveFile($path)
        try {
            $synth.Speak($lineSet[$i])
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
