# Staff login: setup guide

After this change the radar page shows nothing but a sign-in box. Posts load
only after a staff member signs in with the email and password you gave them.
Nobody can read the data from the link, the page source or the public key.

You do steps 1 to 4 **once**, in this order. Step 5 is how you add each person.

## 1. Lock the database (2 min)
1. Open your project at https://supabase.com/dashboard
2. Left menu: **SQL Editor** → **New query**
3. Open `staff_login.sql` from this repo, copy all of it, paste, press **Run**.
   You should see *Success*.

From this moment the old page can no longer read statuses. That is expected:
finish steps 2 to 4 right away.

## 2. Stop strangers from signing up (30 sec, important)
1. Left menu: **Authentication** → **Sign In / Providers**
2. Turn **off** "Allow new users to sign up" → **Save**.

Without this, anyone could make their own account and get in.

## 3. Tell Supabase where the page lives (30 sec)
1. **Authentication** → **URL Configuration**
2. **Site URL**: `https://syntax-technologies-sdn-bhd.github.io/my-viral-radar/` → **Save**
3. Under **Redirect URLs** press **Add URL** and add the same address followed by `**`
   (`https://syntax-technologies-sdn-bhd.github.io/my-viral-radar/**`).

## 4. Publish the new page
1. Merge the pull request.
2. GitHub → repo → **Actions** → **Deploy Dashboard** → **Run workflow**.
3. Open the page: you should see the 员工登录 box. Add yourself (step 5) and sign in.

## 5. Add a staff member (1 min each)
1. **Authentication** → **Users** → **Add user** → **Create new user**
2. Type their work email and a temporary password (8+ characters).
3. Keep **Auto Confirm User** ticked → **Create user**.
4. Give them the link and the temporary password in person or on WhatsApp.
5. After they sign in, they press **改密码** (bottom-left of the page) to set their own.

Why not "Send invitation"? Supabase's built-in email only delivers to people on
your Supabase team and only a few per hour. Invitations and "忘记密码" emails
work for everyone only after you add your own email sender
(**Authentication** → **Emails** → **SMTP Settings**). The page already handles
those links if you set that up later.

## Remove someone
**Authentication** → **Users** → the "…" on their row → **Delete user**.
They are locked out within an hour at most (when their current sign-in expires).

## Someone forgot their password
Delete their user and create it again with a new temporary password
(their statuses and the posts are not affected).
