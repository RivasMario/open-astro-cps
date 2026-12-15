# Serve the docs pages on a fixed port so the status boards stay reachable.
# Run from this directory:  powershell -ExecutionPolicy Bypass -File serve.ps1
$port = if ($args[0]) { [int]$args[0] } else { 8900 }
Write-Host "Serving $PWD on http://127.0.0.1:$port/  (Ctrl+C to stop)"
python -m http.server $port
