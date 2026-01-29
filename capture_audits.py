import asyncio
import os
import json
from datetime import datetime
import pytz
from playwright.async_api import async_playwright
from wow.environment.states import get_sys_audit
from wow.environment.utils.agentic_tasks import enhance_audits_with_display_values
from wow.environment.agent import WorldModelAgent

async def main():
    agent = WorldModelAgent()
    capture_triggered = {'value': False}

    async def trigger_capture():
        capture_triggered['value'] = True

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()

        await page.goto(os.getenv('SNOW_INSTANCE_URL'))
        await page.fill('#user_name', os.getenv('SNOW_INSTANCE_UNAME'))
        await page.fill('#user_password', os.getenv('SNOW_INSTANCE_PWD'))
        await page.click('#sysverb_login')
        await page.wait_for_load_state('networkidle')

        await page.expose_function('triggerCapture', trigger_capture)

        async def setup_listener_on_frame(frame):
            try:
                await frame.evaluate("""
                    if (!window.captureListenerSetup) {
                        document.addEventListener('keydown', (e) => {
                            if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key === 'R') {
                                e.preventDefault();
                                if (window.triggerCapture) {
                                    window.triggerCapture();
                                } else if (window.parent && window.parent.triggerCapture) {
                                    window.parent.triggerCapture();
                                } else if (window.top && window.top.triggerCapture) {
                                    window.top.triggerCapture();
                                }
                                console.log('Capture triggered!');
                                (document.body || document.documentElement).style.border = '5px solid green';
                                setTimeout(() => (document.body || document.documentElement).style.border = '', 500);
                            }
                        });
                        window.captureListenerSetup = true;
                        console.log('Listener setup on frame:', document.location.href);
                    }
                """)
            except:
                pass

        async def setup_all_listeners():
            await setup_listener_on_frame(page.main_frame)
            for frame in page.frames:
                await setup_listener_on_frame(frame)

        page.on('framenavigated', lambda frame: asyncio.create_task(setup_listener_on_frame(frame)))
        await setup_all_listeners()
        print("Ready. Press Ctrl+Shift+R (Cmd+Shift+R on Mac) to register timestamps.")

        while True:
            if capture_triggered['value']:
                capture_triggered['value'] = False

                start_ts = datetime.now(pytz.timezone('GMT')).strftime("%Y-%m-%d %H:%M:%S")
                print(f"Start: {start_ts}")

                await asyncio.sleep(10)

                end_ts = datetime.now(pytz.timezone('GMT')).strftime("%Y-%m-%d %H:%M:%S")
                print(f"End: {end_ts}")

                audits = get_sys_audit(start_ts, end_ts)
                enhanced = await enhance_audits_with_display_values(audits)

                state_diff = agent._generate_ground_truth_state(enhanced, "", "manual")

                with open('audits.json', 'w') as f:
                    json.dump(state_diff.model_dump(mode='json'), f, indent=2)
                print(f"Saved {len(enhanced)} audits")
                print("Ready for next capture.")

            await asyncio.sleep(0.1)

if __name__ == '__main__':
    asyncio.run(main())
