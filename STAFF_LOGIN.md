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
your Supabase team and only 2 per hour. Invitations and 忘记密码 emails work for
everyone only after step 6.

## 6. Email sender for 忘记密码 (Gmail, 5 min, once)
syntech.com.my mail runs on Google Workspace, so the reset emails go out
through one of your Gmail accounts.

1. Sign in to Google with the account that will send, e.g. `bryan.cheong@syntech.com.my`.
2. https://myaccount.google.com/security → turn on **2-Step Verification**
   (if it is missing, turn on "Allow users to turn on 2-Step Verification" in Google Admin first).
3. https://myaccount.google.com/apppasswords → name it `Supabase radar` → **Create**.
   Copy the 16-letter password (shown once; spaces don't matter).
4. Supabase → **Authentication** → **Emails** → **SMTP Settings** → turn on **Enable custom SMTP**:
   - Sender email: the same Gmail address
   - Sender name: `爆款雷达`
   - Host: `smtp.gmail.com`  Port: `465`
   - Username: the same Gmail address  Password: the 16-letter app password
   - **Save changes**
5. Optional: **Emails** → **Templates** → **Reset Password**: Chinese subject and text
   (keep the `{{ .ConfirmationURL }}` link in the body).

If you change that Google account's password later, Google cancels the app
password: make a new one and paste it in step 4 again.

## How 忘记密码 works
1. On the sign-in box press **忘记密码?** and type the email.
2. The page first checks the email is a staff account. A typo or unknown email
   gets "这个邮箱没有开员工账号" and no email is sent.
3. If it is a staff account, Supabase sends the reset email. The link works for
   1 hour, once. It opens the radar page with **设置新密码**; after saving, they are signed in.
4. The same email can ask again after 1 minute.

## Display names
Shown in Supabase's Users list and on the page's sign-out button (退出 Bryan).
Supabase → **SQL Editor**, change the email and name, **Run**:

```sql
update auth.users
   set raw_user_meta_data = coalesce(raw_user_meta_data, '{}'::jsonb) || '{"display_name": "Bryan Cheong"}'
 where email = 'bryan.cheong@syntech.com.my';
```
Staff see the new name the next time they sign in (or within an hour).

## Remove someone
**Authentication** → **Users** → the "…" on their row → **Delete user**.
They are locked out within an hour at most (when their current sign-in expires).

## Someone forgot their password
They press **忘记密码?** on the sign-in box (needs step 6). Without step 6:
**Authentication** → **Users** → their row → **Reset password**/**Send password recovery**
only reaches people on your Supabase team, so instead delete their user and
create it again with a new temporary password (their statuses and the posts
are not affected).
