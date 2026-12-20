#requires -Version 5.1
param([Parameter(Mandatory)][string]$Request, [Parameter(Mandatory)][string]$OutputPath)
$ErrorActionPreference = 'Stop'
$data = [IO.File]::ReadAllText($Request) | ConvertFrom-Json
if (-not $data.provider -or $data.provider -eq 'sapi') {
    Add-Type -AssemblyName System.Speech
    $speaker = [System.Speech.Synthesis.SpeechSynthesizer]::new()
    try {
        $speaker.SetOutputToWaveFile($OutputPath)
        $speaker.SelectVoice([string]$data.voice)
        $speaker.Rate = [int]$data.rate
        $speaker.Speak([string]$data.text)
    } finally { $speaker.Dispose() }
    return
}
if ($data.provider -ne 'winrt') {
    throw 'Unsupported speech provider.'
}
$voiceId = [string]$data.voiceId
if (-not $voiceId) { throw 'WinRT voice id is not configured.' }

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$synthType = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$streamType = [Windows.Media.SpeechSynthesis.SpeechSynthesisStream, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$voice = @($synthType::AllVoices | Where-Object { $_.Id -eq $voiceId })
if ($voice.Count -ne 1) { throw 'Expected one local voice matching the configured id.' }
$method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
    $_.GetGenericArguments().Length -eq 1 -and $_.GetParameters().Length -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}
if (@($method).Count -ne 1) { throw 'WinRT AsTask unavailable.' }
$asTask = $method.MakeGenericMethod($streamType)
$synth = $synthType::new()
try {
    $synth.Voice = $voice[0]
    if ($data.rate -ne 0) {
        $synth.Options.SpeakingRate = [Math]::Pow(2.0, [double]$data.rate / 10.0)
    }
    $operation = $synth.SynthesizeTextToStreamAsync([string]$data.text)
    $task = $asTask.Invoke($null, @($operation))
    if (-not $task.Wait(30000)) { throw 'WinRT synthesis timed out.' }
    $audio = $task.GetAwaiter().GetResult()
    try {
        $reader = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($audio.GetInputStreamAt(0))
        try {
            $file = [IO.File]::Open($OutputPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
            try {
                $reader.CopyTo($file)
                if ($file.Length -le 44 -or $file.Length -ne $audio.Size) {
                    throw "Incomplete speech file $OutputPath."
                }
            } finally { $file.Dispose() }
        } finally { $reader.Dispose() }
    } finally { $audio.Dispose() }
} finally { $synth.Dispose() }
