/** The rolling 24 h Search views name no times, so every visitor asks for the
 * same reply and the server has it ready (casm_monitor/web/ready.py). */
export const rollingQuery=(zone:string)=>new URLSearchParams({time_tz:zone}).toString();
/** An unchanged view answers a poll without a body, so polling often is cheap
 * and shows the server's next copy within a minute. */
export const ROLLING_POLL_MS=60000;
