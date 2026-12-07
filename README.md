:star2: **All credit goes to Benjamin Bajic for his initial time logging script.** :star2:

:heavy_exclamation_mark: **Occasionally backup your _data_ folder to insure your data is not lost** :heavy_exclamation_mark:

# How to run the app

Rename *.jira-env.example* to *.jira-env* and populate it with valid data. Run with `docker compose up --build -d`. Access the app via *localhost:5000*. Data is preserved when tab closes.

> :information_source: Install web page as application (Edge: *More Tools -> Apps -> Install this site as an app*) so you don't have to access it via browser, but just like any other app.

# Capabilities

### View Tickets For Current Sprint

For every board specified in _.jira-env_, tickets are fetched for current sprint. You can filter by board, pin each ticket or give it alias.

### View Saved Tickets

All tickets previosuly logged by the application can be found here. You can retroactively add tickets to this list without logging them via the app. Each ticket can be pinned to the top, given alias to or removed from the list.

### General Scratchpad

Write down whatever you want

> :information_source: Scratchpad content is preserved across all time logging submitions and exiting the tab/app  
> :information_source: Scratchpad content is not sent to Jira  

### Time Logging

Ticket IDs can be autofilled by typing the ticket ID or alias given to the saved ticket/ticket in current sprint beforehand. Time format should be specified as Xh Ymin

> :warning: For a certain date, you can log the time only once  

> :information_source: Daily notes textbox content is saved locally and is not sent to Jira  
> :information_source: Everything that you've written is preserved accross the tab/app closing and re-opening. If you accidentally close the tab/app, all of the data will be restored

Once the data is filled, click the submit button and data will be sent to Jira. Result of the script execution will be shown below the submit button. 

### Calculate Logged Time

For a given time span, app can calculate logged time either based on local logs, or if a certain date is missing go to Jira to fetch the worklogs and sum them up.

### View Previous Logs

You can view all the logs and the notes for previously logged days. You can either view the data for a specific day, or last 10 logs.

### Clear Old Logs

Since data can pile up after some time, you can remove all the data older than date you specify.

### Data Storage

All data is stored in *./data* and *./data/previous_logs* in the root directory of the project.