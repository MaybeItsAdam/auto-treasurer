from playwright.sync_api import sync_playwright, TimeoutError

def create_safari_auth_state():
    with sync_playwright() as p:
        # Launch WebKit, the engine behind Safari
        browser = p.webkit.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        print("ACTION REQUIRED: Please log in to your institution in the Safari/WebKit window.")
        page.goto("https://studentsunionucl.org/forms/payment-request-form")

        try:
            # ⚠️ You will need to find the post-login selector again for Safari if it differs
            logged_in_selector = "a[title='Log out']"

            page.wait_for_selector(logged_in_selector, timeout=120000)

            print("✅ Login detected! Saving authentication state to 'auth.json'...")
            context.storage_state(path="auth.json")
            print("✅ Authentication state saved successfully.")

        except TimeoutError:
            print("❌ Timed out waiting for login.")

        finally:
            print("You can now close the browser.")
            browser.close()

if __name__ == "__main__":
    create_safari_auth_state()
