<?php
/**
 * heartbeat.php – Receives a keep-alive ping from the Raspberry Pi
 * boiler controller every 15 minutes. Writes the current Unix timestamp
 * to a local file so the cPanel cron watchdog can check it.
 * Also stores the Pi's health alert text (alert=...) in alert.txt.
 *
 * Place at: public_html/boiler/heartbeat.php
 * Keep the token secret — it's the only thing preventing others from
 * pinging this endpoint and masking a real Pi outage.
 */

define("SECRET_TOKEN", "REPLACE_WITH_YOUR_SECRET_TOKEN");

// Validate token
if (!isset($_GET["token"]) || $_GET["token"] !== SECRET_TOKEN) {
    http_response_code(403);
    exit;
}

// Write current timestamp
file_put_contents(__DIR__ . "/last_heartbeat.txt", time());

// Health alerts from the Pi (furnace power measurement). Empty = all clear.
// Only touched when the parameter is present, so an older Pi script that
// doesn't send it leaves any existing alert alone. watchdog.php emails it.
if (isset($_GET["alert"])) {
    $alert = trim(substr($_GET["alert"], 0, 2000));
    if ($alert !== "") {
        file_put_contents(__DIR__ . "/alert.txt", $alert);
    } elseif (file_exists(__DIR__ . "/alert.txt")) {
        unlink(__DIR__ . "/alert.txt");
    }
}
http_response_code(200);
