import XCTest

/// The flows a person drives, on the simulator against the recorded backend
/// (`-neema-canned`: `CannedBackend` in the app). The scroll test starts with a
/// fixture session. The other tests sign in through the canned sign-in form.
/// Elements are found by the accessibility labels the screens already carry
/// for VoiceOver, and the sign-in form by its identifiers.
final class NeemaUITests: XCTestCase {
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = XCUIApplication()
        app.launchArguments = ["-neema-canned"]
        if name.contains("DeepLink") { app.launchArguments += ["-neema-open", "254712345678"] }
        if name.contains("testInboxControlsAndDockFollowScrollDirection") { app.launchArguments += ["-neema-scroll-fixture"] }
        app.launch()
    }

    override func tearDown() {
        app.terminate()
        app = nil
    }

    // MARK: Helpers

    /// A bottom tab or sidebar row by its label: "Inbox" also matches "Inbox, 2 new".
    private func nav(_ label: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "label == %@ OR label BEGINSWITH %@", label, label + ",")).firstMatch
    }

    /// Any element whose label carries the text (a row may fold its texts into one element).
    private func text(_ s: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS[c] %@", s)).firstMatch
    }

    private func signIn(password: String = "neema", file: StaticString = #filePath, line: UInt = #line) {
        let email = app.textFields["login.email"]
        XCTAssertTrue(email.waitForExistence(timeout: 15), "the sign-in form did not appear", file: file, line: line)
        type("moses@bethanyhouse.co.ke", into: email)
        type(password, into: app.secureTextFields["login.password"])
        app.buttons["login.submit"].tap()
    }

    /// Typing only once the field holds the keyboard: on a busy simulator a single tap can land
    /// before the field takes focus ("Neither element nor any descendant has keyboard focus").
    private func type(_ text: String, into field: XCUIElement) {
        let focused = NSPredicate(format: "hasKeyboardFocus == true")
        for _ in 0..<3 {
            field.tap()
            if XCTWaiter().wait(for: [XCTNSPredicateExpectation(predicate: focused, object: field)], timeout: 3) == .completed { break }
        }
        field.typeText(text)
    }

    private func signedIn(file: StaticString = #filePath, line: UInt = #line) {
        let shown = nav("Inbox").waitForExistence(timeout: 20)
        // What was on screen instead, in the build log (the hierarchy as VoiceOver sees it).
        if !shown { print("neema-ui: no shell after sign-in; hierarchy:\n\(app.debugDescription)") }
        XCTAssertTrue(shown, "the shell did not appear after sign-in", file: file, line: line)
    }

    // MARK: Sign-in

    func testSignInOpensTheInbox() {
        signIn()
        signedIn()
        XCTAssertTrue(nav("Inbox").isSelected)
        // The first thread of the fixtures is on the list.
        XCTAssertTrue(text("Fr. Peter Kamau").waitForExistence(timeout: 15))
        XCTAssertFalse(app.textFields["login.email"].exists)
    }

    func testWrongPasswordKeepsTheFormAndSaysSo() {
        signIn(password: "not-it")
        XCTAssertTrue(text("Invalid email or password").waitForExistence(timeout: 15))
        XCTAssertTrue(app.textFields["login.email"].exists)
        XCTAssertFalse(nav("Inbox").exists)
    }

    // MARK: Navigation

    func testInboxControlsAndDockFollowScrollDirection() {
        signedIn()
        let firstConversation = text("Fr. Peter Kamau")
        XCTAssertTrue(firstConversation.waitForExistence(timeout: 15))
        let list = app.scrollViews["inbox.scroll"]
        let masthead = app.buttons["Open navigation menu"]
        let filters = app.buttons["More filters"]
        let dock = nav("Inbox")
        XCTAssertTrue(list.exists)
        XCTAssertTrue(masthead.isHittable)
        XCTAssertTrue(filters.isHittable)

        list.swipeUp(velocity: .slow)
        let hidden = NSPredicate(format: "hittable == false")
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: hidden, object: dock)], timeout: 5), .completed)
        XCTAssertFalse(filters.isHittable)
        XCTAssertTrue(masthead.isHittable)
        captureInbox("Reading")

        // Give the reverse swipe room to restore the controls before the list reaches the top.
        list.swipeUp(velocity: .slow)
        list.swipeDown(velocity: .slow)
        XCTAssertTrue(dock.waitForExistence(timeout: 10))
        XCTAssertFalse(firstConversation.isHittable, "the dock returned only after reaching the top")
        XCTAssertTrue(filters.isHittable)
        XCTAssertTrue(masthead.isHittable)
        captureInbox("Controls restored")

        filters.tap()
        let paused = app.buttons["Paused"]
        XCTAssertTrue(paused.isHittable)
        list.swipeUp(velocity: .slow)
        XCTAssertTrue(filters.isHittable)
        XCTAssertTrue(paused.isHittable)
        XCTAssertTrue(dock.isHittable)
    }

    private func captureInbox(_ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testBottomTabsSwitchScreens() {
        signIn()
        signedIn()
        for label in ["Calls", "Orders", "Inbox"] {
            let tab = nav(label)
            XCTAssertTrue(tab.waitForExistence(timeout: 10), label)
            tab.tap()
            XCTAssertTrue(tab.waitForExistence(timeout: 5))
            XCTAssertTrue(tab.isSelected, "\(label) did not become the current tab")
        }
    }

    func testMoreOpensTheDrawerToSettings() {
        signIn()
        signedIn()
        let more = nav("More")
        if more.waitForExistence(timeout: 5) {
            // A phone: the fifth tab opens the drawer with the rest of the navigation.
            more.tap()
            let settings = nav("Settings")
            XCTAssertTrue(settings.waitForExistence(timeout: 10))
            settings.tap()
            XCTAssertTrue(more.waitForExistence(timeout: 5))
            XCTAssertTrue(more.isSelected, "More is lit while a drawer screen is current")
        } else {
            // A wide window: the sidebar is docked.
            let settings = nav("Settings")
            XCTAssertTrue(settings.waitForExistence(timeout: 10))
            settings.tap()
            XCTAssertTrue(settings.isSelected)
        }
    }

    func testOrdersShowsTheFixturesOrder() {
        signIn()
        signedIn()
        nav("Orders").tap()
        XCTAssertTrue(text("BH-1042").waitForExistence(timeout: 15))
    }

    // MARK: The thread

    func testOpeningAThreadShowsIt() {
        signIn()
        signedIn()
        let row = text("Fr. Peter Kamau")
        XCTAssertTrue(row.waitForExistence(timeout: 15))
        row.tap()
        // The full-screen thread on a phone: the header's actions and the messages.
        XCTAssertTrue(app.buttons["Call on WhatsApp"].waitForExistence(timeout: 15))
        XCTAssertTrue(text("Can you deliver to Nyeri by Friday?").waitForExistence(timeout: 15))
        let back = app.buttons["Back to inbox"]
        XCTAssertTrue(back.exists)
        back.tap()
        XCTAssertTrue(row.waitForExistence(timeout: 15))
        XCTAssertTrue(nav("Inbox").isHittable)
    }

    /// A deep link that arrived signed out (`neema://?open=254712345678`, a notification tap) is kept and
    /// opens the thread right after sign-in: the path `AppModel.openConversationFor` takes on the main thread.
    func testADeepLinkOpensTheThreadAfterSignIn() {
        signIn()
        XCTAssertTrue(app.buttons["Call on WhatsApp"].waitForExistence(timeout: 20), "the deep link did not open the thread")
        XCTAssertTrue(text("Fr. Peter Kamau").waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["Back to inbox"].exists)
    }

    // MARK: Sign-out

    func testSignOutReturnsToTheForm() {
        signIn()
        signedIn()
        let more = nav("More")
        if more.waitForExistence(timeout: 5) { more.tap() }
        let account = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Account:'")).firstMatch
        XCTAssertTrue(account.waitForExistence(timeout: 10))
        account.tap()
        let signOut = app.buttons["Sign out"]
        XCTAssertTrue(signOut.waitForExistence(timeout: 10))
        signOut.tap()
        XCTAssertTrue(app.textFields["login.email"].waitForExistence(timeout: 15))
    }
}
