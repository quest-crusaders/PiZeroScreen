import socket
import requests
from aiohttp import web
import asyncio
import json
from time import sleep
from threading import Thread
import os
import subprocess
import re

import data_management as dm
import http_handler as hh
import admin_handler as ah
import logging_manager as lm
import qr_code


regex_ip = re.compile("(?<=inet )[12]?[0-9][0-9]?\\.[12]?[0-9][0-9]?\\.[12]?[0-9][0-9]?\\.[12]?[0-9][0-9]?(?=/)")

# Ensure subfolder exist
try:
    os.mkdir("./data")
except FileExistsError:
    pass
try:
    os.mkdir("./static")
except FileExistsError:
    pass
try:
    os.mkdir("./fonts")
except FileExistsError:
    pass


def get_ip():
    s = str(subprocess.check_output("ip address show wlan0", shell=True))
    start, end = regex_ip.search(s).span()
    return s[start:end]


def udp_server_discovery():
    udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_socket.bind(("255.255.255.255", 2000))
    while True:
        msg, addr = udp_socket.recvfrom(1024)
        if msg == b'pi0screen':
            bstr = ("http://" + get_ip() + ":" + dm.config.get("server", "port")).encode("utf-8")
            udp_socket.sendto(bstr, addr)
            lm.log("Server Discover from:", addr, msg_type=lm.LogType.SystemInfo)


async def loop_grabber(request):
    global LOOP
    LOOP = asyncio.get_running_loop()
    return hh.index(request)


LOOP = None
app = web.Application()
app.add_routes([
                web.get('/', loop_grabber), # loop_grabber returns hh.index()
                web.get('/favicon.ico', hh.icon),
                web.get('/{file}.css', hh.css),
                web.static('/fonts/', './fonts/'),
                web.static('/js/', './js/'),
                web.static('/static/', './static/'),
                web.get('/ws', hh.websocket_handler),

                web.get('/timetable.html', hh.get_table),
                web.get('/timetable.csv', hh.get_table),

                web.post("/login", ah.login),
                web.post("/admin/add_event", ah.post_add_entry),
                web.post("/admin/edit_event", ah.post_edit_entry),
                web.post("/admin/delete_event", ah.post_delete_entry),
                web.post("/admin/reset_table", ah.post_reset_table),
                web.post("/admin/submit_table", ah.post_submit_table),
                web.post("/admin/screens", ah.post_screen_layout),
                web.post("/admin/warning", ah.post_warning),
                web.post("/admin/msg_of_the_day", ah.post_msg_of_the_day),
                web.post("/admin/purge_screens", ah.post_purge_screens),
                web.get("/admin/logs", ah.get_logs),
                web.get("/admin/screens", ah.get_screens),
                web.get("/admin", ah.get_login),
                web.get("/admin/logout", ah.logout),
                web.get("/admin/time_table", ah.get_timetable),
                web.get("/admin/{file:.*}.html", ah.get_admin_page)
])

def data_update_loop():
    global LOOP
    loop_count = 0
    sleep(5)
    current_events = {}
    next_events = {}
    msg_of_the_day = dm.msg_of_the_day
    for L in dm.get_locations():
        current_events[L] = [dm.get_current_event(L)]
        next_events[L] = dm.get_next_event(L)
    while True:
        loop_count += 1
        sleep(30)
        if LOOP is None:
            if loop_count > 1: # its only unexpected to not be set after the first run
                lm.log("async_loop not set!", lm.LogType.Error)
            requests.get("http://" + dm.config.get("server", "host") + ":" + dm.config.get("server", "port"))
            continue
        if msg_of_the_day != dm.msg_of_the_day:
            lm.log("Updating Screens Message", msg_type=lm.LogType.ScreenInfoUpdated)
            msg_of_the_day = dm.msg_of_the_day
            my_data = {"id": "msg_of_the_day", "html": msg_of_the_day}
            for ws in hh.CLIENTS:
                asyncio.run_coroutine_threadsafe(ws.send_str(json.dumps(my_data)), LOOP)
        update = []
        for L in dm.get_locations():
            uc = len(update)
            current_event = current_events.get(L)
            next_event = next_events.get(L)
            if current_event != dm.get_current_event(L):
                current_event = dm.get_current_event(L)
                current_events[L] = current_event
                for ws in hh.CLIENTS:
                    if L in hh.location_map.get(hh.CLIENTS.get(ws)):
                        if not ws in update and not ws in hh.preview_list:
                            update.append(ws)
            if next_event != dm.get_next_event(L):
                next_event = dm.get_next_event(L)
                next_events[L] = next_event
                for ws in hh.CLIENTS:
                    if L in hh.location_map.get(hh.CLIENTS.get(ws)):
                        if not ws in update and not ws in hh.preview_list:
                            update.append(ws)
            if len(update) > uc:
                lm.log("Updating Screens at", L, msg_type=lm.LogType.ScreenInfoUpdated)
        for ws in update:
            asyncio.run_coroutine_threadsafe(hh.send_data(ws), LOOP)


if __name__ == '__main__':
    if not dm.load_data():
        print('\033[91m', "No config found! creating default.", '\033[0m')
        exit(1)
    ip = dm.config.get("server", "host")
    if ip == "255.255.255.255":
        ip = get_ip()
    admin_url = "http://" + ip + ":" + dm.config.get("server", "port") + "/admin"
    lm.log("STARTED AT:", dm.get_timestamp(), msg_type=lm.LogType.SystemInfo)
    lm.log("Visit Admin Panel at:", admin_url, msg_type=lm.LogType.SystemInfo)
    qr_code.print_bitmap(qr_code.encode(admin_url))
    discovery_thread = Thread(target=udp_server_discovery)
    discovery_thread.daemon = True
    discovery_thread.start()
    update_thread = Thread(target=data_update_loop)
    update_thread.daemon = True
    update_thread.start()
    web.run_app(app, port=int(dm.config.get("server", "port")), host=dm.config.get("server", "host"),print="")
