<?php
/**
 * watchdog.php – Checks whether the boiler controller (the server)
 * has pinged recently. Run via cPanel cron every 30 minutes.
 *
 * Place at: public_html/boiler/watchdog.php
 *
 * cPanel cron command:
 *   /usr/local/bin/php /home/YOUR_CPANEL_USERNAME/public_html/boiler/watchdog.php
 *
 * cPanel will email the output to your account address whenever the
 * script produces any output — i.e. when the server is silent, or when the server
 * reports a health alert (see the alert section at the bottom).
 * No output = no email = everything is fine.
 *
 * NOTE: This is a notification-only watchdog. The actual boiler
 * fail-safe runs independently on the Shelly device via a local
 * watchdog script, and is not affected by internet outages.
 * An alert here during a brief internet outage is a false alarm
 * and can be safely ignored if the boiler is working normally.
 */

define("HEARTBEAT_FILE",    __DIR__ . "/last_heartbeat.txt");
define("WATCHDOG_TIMEOUT",  30 * 60);   // 30 minutes — one missed ping

// Check if heartbeat file exists at all
if (!file_exists(HEARTBEAT_FILE)) {
    echo "ALERT: No heartbeat file found — the server may never have pinged, or the file was deleted.\n";
    echo "Expected location: " . HEARTBEAT_FILE . "\n";
    exit(1);
}

$last_beat = intval(file_get_contents(HEARTBEAT_FILE));
$age       = time() - $last_beat;

if ($age > WATCHDOG_TIMEOUT) {
    $mins = round($age / 60);
    echo "ALERT: boiler controller (the server) has been silent for {$mins} minutes.\n";
    echo "Last heartbeat: " . date("Y-m-d H:i:s", $last_beat) . "\n";
    echo "\n";
    echo "The boiler's local Shelly watchdog script will have forced the boiler ON\n";
    echo "if the server is genuinely down. Check the server at your earliest convenience.\n";
    echo "\n";
    echo "If there was a known internet outage, this alert can be safely ignored.\n";
    exit(1);
}

// ── Health alerts relayed by the server (see heartbeat.php) ──────────────────────
// Email once when an alert appears or changes, then a daily reminder while it
// lasts, and once when it clears. alert_sent.json remembers what was sent.
define("ALERT_FILE",      __DIR__ . "/alert.txt");
define("ALERT_SENT_FILE", __DIR__ . "/alert_sent.json");
define("ALERT_REMIND",    24 * 3600);

$alert = file_exists(ALERT_FILE) ? trim(file_get_contents(ALERT_FILE)) : "";
$sent  = file_exists(ALERT_SENT_FILE) ? json_decode(file_get_contents(ALERT_SENT_FILE), true) : null;

if ($alert !== "") {
    $changed = !$sent || $sent["text"] !== $alert;
    if ($changed || time() - $sent["time"] >= ALERT_REMIND) {
        echo ($changed ? "ALERT" : "REMINDER (still active)") . " from the boiler controller:\n\n";
        echo $alert . "\n\n";
        if (stripos($alert, "furnace") !== false) {
            echo "Furnace: python3 furnace_snapshot.py  (on the server)\n";
        }
        if (strpos($alert, "Server:") !== false) {
            echo "Server: sudo python3 /srv/server-health/server_health.py --show\n";
        }
        file_put_contents(ALERT_SENT_FILE, json_encode(["text" => $alert, "time" => time()]));
    }
} elseif ($sent) {
    echo "RESOLVED: the boiler controller's alert has cleared.\n\n";
    echo "Was: " . $sent["text"] . "\n";
    unlink(ALERT_SENT_FILE);
}

// No output = no email from cPanel cron
exit(0);
