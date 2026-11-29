/* =====================================================================================
   99_teardown.sql  -  remove everything this project created in Snowflake.
   Run as ACCOUNTADMIN when you are finished, so nothing keeps using credits.
   ===================================================================================== */
USE ROLE ACCOUNTADMIN;

DROP DATABASE IF EXISTS INSURANCE_DB;
DROP WAREHOUSE IF EXISTS TRANSFORM_WH;
DROP WAREHOUSE IF EXISTS REPORTING_WH;
DROP USER IF EXISTS SVC_ADF;
DROP ROLE IF EXISTS INSURANCE_REPORTER;
DROP ROLE IF EXISTS INSURANCE_TRANSFORMER;
DROP STORAGE INTEGRATION IF EXISTS AZURE_LAKE_INT;
DROP RESOURCE MONITOR IF EXISTS INSURANCE_RM;
